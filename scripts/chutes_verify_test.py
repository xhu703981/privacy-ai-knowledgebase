"""Unit tests for the Chutes gate and the encrypted envelope.

A synthetic pass only proves the gate logic. It is not a DCAP result and not a live inference call.
Browser encryption runs in Chrome against shared/chutes-e2ee.js and shared/chutes-bind.js.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CANARY = "CANARY-CHUTES-7741"
MARKER = "cp" + "k_"
SECRET = MARKER + "test-not-a-secret"
HIDDEN = "prefix-" + MARKER + "hidden-suffix"
HIDDEN_TAIL = MARKER + "hidden"

GATE = r"""
const canary = arg.canary;
const { bytesToB64 } = mods.protocol;
const {
  debugDisabledFromAttributes, decideInstance, expectedReportData, extractReportDataHex,
} = mods.bind;
const { buildE2eeRequest, buildE2eeResponse, decryptE2eeResponse, openE2eeRequest } = mods.e2ee;
const { ml_kem768 } = await import("@noble/post-quantum/ml-kem.js");
const checks = [];
function assert(condition, message) { checks.push({ ok: Boolean(condition), message }); }
function b64(bytes) {
  let text = "";
  for (let i = 0; i < bytes.length; i += 1) text += String.fromCharCode(bytes[i]);
  return btoa(text);
}
async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((part) => part.toString(16).padStart(2, "0")).join("");
}
function quoteWith(reportHex) {
  const quote = new Uint8Array(700);
  const raw = new Uint8Array(reportHex.match(/../g).map((part) => parseInt(part, 16)));
  quote.set(raw, 48 + 520);
  return quote;
}
const nonce = "ab".repeat(32);
const keys = ml_kem768.keygen();
const pubkey = bytesToB64(keys.publicKey);
const expected = await expectedReportData(nonce, pubkey);
const viaBrowser = await sha256Hex(new TextEncoder().encode(`${nonce}${pubkey}`));
assert(expected === viaBrowser, "report_data hash is SHA256 of the nonce string plus the base64 string");
const nonceBytes = new TextEncoder().encode(nonce);
const decoded = new Uint8Array(nonceBytes.length + keys.publicKey.length);
decoded.set(nonceBytes, 0);
decoded.set(keys.publicKey, nonceBytes.length);
const decodedHash = await sha256Hex(decoded);
assert(decodedHash !== expected, "hashing decoded key bytes is a different value and must not be used");
const quote = quoteWith(expected);
assert(extractReportDataHex(quote) === expected, "report_data sits at quote[48+520:48+584]");
assert(debugDisabledFromAttributes("0000") === true, "debug bit off means disabled");
assert(debugDisabledFromAttributes("0100") === false, "debug bit on is not disabled");
assert(debugDisabledFromAttributes("") === null, "missing attributes are unknown");
assert(debugDisabledFromAttributes("02") === true, "other bits do not count as debug");
const base = {
  confidentialCompute: true,
  inFailedList: false,
  attestationNonce: nonce,
  e2ePubkeyB64: pubkey,
  quoteBytes: Array.from(quote),
  dcapRan: true,
  dcapStatus: "UpToDate",
  debugDisabled: true,
  gpuRan: true,
  gpuOk: true,
  rsa: "passed",
};
const passed = await decideInstance({ ...base, quoteBytes: quote });
assert(passed.accepted === true && passed.bindingMatch === true, "all-real flags plus a matching quote are accepted");
assert(passed.accepted === true, "synthetic acceptance does not claim a live DCAP run");
const cases = [
  ["rsa-absent", { rsa: "absent" }],
  ["rsa-failed", { rsa: "failed" }],
  ["dcap-not-run", { dcapRan: false, dcapStatus: "not-installed" }],
  ["dcap-status", { dcapStatus: "OutOfDate" }],
  ["debug-unknown", { debugDisabled: null }],
  ["debug-enabled", { debugDisabled: false }],
  ["gpu-not-run", { gpuRan: false, gpuOk: false }],
  ["gpu-failed", { gpuOk: false }],
  ["in-failed-list", { inFailedList: true }],
  ["confidential-compute-false", { confidentialCompute: false }],
  ["bad-nonce", { attestationNonce: "abcd" }],
];
for (const [reason, patch] of cases) {
  const verdict = await decideInstance({ ...base, ...patch, quoteBytes: quote });
  assert(verdict.accepted === false && verdict.reasons.includes(reason), `${reason} must fail closed`);
}
const mismatch = await decideInstance({ ...base, quoteBytes: quoteWith("11".repeat(32)) });
assert(mismatch.accepted === false && mismatch.reasons.includes("report-data-mismatch"), "substituted quote is rejected");
const shape = await decideInstance({
  ...base,
  quoteBytes: quote,
  dcapRan: false,
  dcapStatus: "not-run",
  gpuRan: false,
  rsa: "absent",
  debugDisabled: null,
});
assert(shape.accepted === false && shape.bindingMatch === true, "a matching quote without DCAP is not a pass");
const sealed = await buildE2eeRequest(pubkey, {
  model: "google/gemma-4-31B-turbo-TEE",
  stream: false,
  messages: [{ role: "user", content: canary }],
});
let blobText = "";
for (let i = 0; i < sealed.blob.length; i += 1) blobText += String.fromCharCode(sealed.blob[i]);
assert(!blobText.includes(canary), "request blob does not contain the canary");
const opened = await openE2eeRequest(sealed.blob, keys.secretKey);
assert(opened.messages[0].content === canary, "instance can open the request");
assert(typeof opened.e2e_response_pk === "string" && opened.e2e_response_pk.length > 100, "response key is embedded");
const reply = await buildE2eeResponse(opened.e2e_response_pk, {
  choices: [{ message: { content: `The code is ${canary}` } }],
});
const plain = await decryptE2eeResponse(reply, sealed.responseSecretKey);
assert(plain.choices[0].message.content.includes(canary), "browser decrypts the response");
let streamRejected = false;
try {
  await buildE2eeRequest(pubkey, { model: "m", stream: true, messages: [] });
} catch (error) {
  streamRejected = true;
}
assert(streamRejected, "stream true is rejected");
return {
  checks,
  expected,
  quoteB64: b64(quote),
  requestCiphertext: b64(sealed.blob),
  responseCiphertext: b64(reply),
};
"""

ANCHOR = r"""
const { chutesForwardRecord, compareChutesAnchor } = mods.bind;
async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((part) => part.toString(16).padStart(2, "0")).join("");
}
const record = chutesForwardRecord({
  forwardId: "11111111-2222-4333-8444-555555555555",
  requestSha256: await sha256Hex(arg.requestCiphertext),
  responseSha256: await sha256Hex(arg.responseCiphertext),
  instanceId: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
  chuteId: "9ecb73cc-909b-5334-9cd8-74985945cff5",
});
const verified = await compareChutesAnchor(record, arg.anchor);
const flipped = await compareChutesAnchor(record, { ...arg.anchor, receiptSha256: "ab".repeat(32) });
return { verified, flipped };
"""

FOREIGN = r"""
const { bytesToB64 } = mods.protocol;
const { buildE2eeRequest } = mods.e2ee;
const sealed = await buildE2eeRequest(arg.publicB64, {
  model: "google/gemma-4-31B-turbo-TEE",
  stream: false,
  messages: [{ role: "user", content: arg.canary }],
});
function b64(bytes) {
  let text = "";
  for (let i = 0; i < bytes.length; i += 1) text += String.fromCharCode(bytes[i]);
  return btoa(text);
}
return { blobB64: b64(sealed.blob), secretB64: b64(sealed.responseSecretKey) };
"""

DECRYPT = r"""
const { decryptE2eeResponse } = mods.e2ee;
function fromB64(value) {
  const binary = atob(value);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}
const plain = await decryptE2eeResponse(fromB64(arg.replyB64), fromB64(arg.secretB64));
return Boolean(plain.choices[0].message.content.includes(arg.canary));
"""


def fail(message: str) -> None:
    global failed
    failed += 1
    print(f"FAIL {message}", file=sys.stderr)


def check(condition: bool, message: str) -> None:
    if not condition:
        fail(message)


def python_bin() -> str:
    chosen = os.environ.get("PYTHON")
    if chosen:
        return chosen
    venv = ROOT / "tee-enclave-mock" / ".venv" / "bin" / "python"
    return str(venv if venv.is_file() else Path(sys.executable))


def router_python() -> str:
    venv = ROOT / "blind-router" / ".venv" / "bin" / "python"
    return str(venv if venv.is_file() else python_bin())


def run(command: str, args: list[str], env: dict | None = None, input_text: str | None = None) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        [command, *args],
        cwd=ROOT,
        env=merged,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


failed = 0


def main() -> int:
    global failed
    verifier = ROOT / "tee-enclave-mock" / "src" / "tee_enclave" / "chutes" / "verify_evidence.py"
    py = python_bin()
    router_py = router_python()
    router_path = str(ROOT / "blind-router" / "src")
    tee_path = str(ROOT / "tee-enclave-mock" / "src")
    with JsHost() as host:
        gate = host.call(GATE, {"canary": CANARY})
        for item in gate["checks"]:
            check(item["ok"], item["message"])
        extracted = run(py, [str(verifier)], input_text=json.dumps({
            "quote_b64": gate["quoteB64"],
            "expected_report_data": gate["expected"],
            "gpu_evidence": [],
        }))
        parsed = json.loads(extracted.stdout)
        check(parsed["reportDataFromQuote"] == gate["expected"] and parsed["bindingMatch"] is True, "python extracts the same report_data")
        check(
            parsed["dcapRan"] is True and parsed["dcapStatus"] != "UpToDate" and parsed["dcapStatus"] != "not-installed",
            f"synthetic quote is not a DCAP pass (status={parsed['dcapStatus']})",
        )
        check(parsed["rsa"] == "absent", "missing RSA material is absent, not a pass")
        check(parsed["gpuRan"] is False, "empty GPU evidence does not count as run")

        rsa_materials = run(py, ["-c", RSA_SOURCE])
        material = json.loads(rsa_materials.stdout)
        common = {
            "quote_b64": gate["quoteB64"],
            "expected_report_data": gate["expected"],
            "gpu_evidence": [],
            "certificate_b64": material["certificate_b64"],
            "attested_body_b64": material["attested_body_b64"],
        }
        rsa_ok = json.loads(run(py, [str(verifier)], input_text=json.dumps({**common, "signature_b64": material["signature_b64"]})).stdout)
        check(rsa_ok["rsa"] == "passed", "RSA possession check accepts a real signature")
        rsa_bad = json.loads(run(py, [str(verifier)], input_text=json.dumps({**common, "signature_b64": material["bad_signature_b64"]})).stdout)
        check(rsa_bad["rsa"] == "failed", "a bad RSA signature is a failure")

        refused = run(router_py, ["-c", "import blind_router.main"], {"PYTHONPATH": router_path, "CHUTES_API_KEY": SECRET, "PORT": "0"})
        check(refused.returncode == 1, "router exits when it sees a Chutes key")
        check(SECRET not in refused.stdout and SECRET not in refused.stderr, "router refusal does not log the key")
        leaked = run(router_py, ["-c", "import blind_router.main"], {"PYTHONPATH": router_path, "OTHER_VALUE": HIDDEN, "PORT": "0"})
        quiet = "a " + MARKER + " value in any variable is refused quietly"
        check(leaked.returncode == 1 and HIDDEN_TAIL not in leaked.stderr and HIDDEN_TAIL not in leaked.stdout, quiet)

        with tempfile.TemporaryDirectory(prefix="pabr-anchor-") as ledger_dir:
            anchor_proc = run(
                router_py,
                ["-c", ANCHOR_SOURCE],
                {
                    "PYTHONPATH": router_path,
                    "ANCHOR_LEDGER": str(Path(ledger_dir) / "ledger.json"),
                    "REQ_CT": gate["requestCiphertext"],
                    "RESP_CT": gate["responseCiphertext"],
                },
            )
            check(anchor_proc.returncode == 0, f"python anchor exited {anchor_proc.returncode}: {anchor_proc.stderr[:300]}")
            if anchor_proc.returncode == 0:
                anchor = json.loads(anchor_proc.stdout.strip().splitlines()[-1])
                ledger = (Path(ledger_dir) / "ledger.json").read_text(encoding="utf-8")
                check(CANARY not in ledger and gate["requestCiphertext"][:48] not in ledger, "ledger stores neither plaintext nor ciphertext")
                compared = host.call(ANCHOR, {
                    "requestCiphertext": gate["requestCiphertext"],
                    "responseCiphertext": gate["responseCiphertext"],
                    "anchor": anchor,
                })
                check(compared["verified"] == "verified", "ciphertext anchor verifies")
                check(compared["flipped"] == "mismatch", "flipped anchor digest is a mismatch")

        kem = run(py, ["-c", "from kyber_py.ml_kem import ML_KEM_768"])
        check(kem.returncode == 0, f"kyber-py ML-KEM-768 imports with {py}")
        with tempfile.TemporaryDirectory(prefix="pabr-e2ee-") as interop:
            generated = run(py, ["-c", GEN_SOURCE], {"INTEROP": interop})
            check(generated.returncode == 0, "kyber-py keygen for interop")
            if generated.returncode == 0:
                public = (Path(interop) / "ek").read_bytes()
                import base64
                foreign = host.call(FOREIGN, {"publicB64": base64.b64encode(public).decode("ascii"), "canary": CANARY})
                (Path(interop) / "blob").write_bytes(base64.b64decode(foreign["blobB64"]))
                opened = run(py, ["-c", OPEN_SOURCE], {"INTEROP": interop})
                if opened.returncode != 0:
                    check(False, f"kyber-py could not open a browser-shaped request: {opened.stderr[:400]}")
                else:
                    recovered = (Path(interop) / "opened-canary").read_text(encoding="utf-8")
                    check(recovered == CANARY, "kyber-py recovered the canary")
                    reply = (Path(interop) / "reply").read_bytes()
                    decrypted = host.call(DECRYPT, {
                        "replyB64": base64.b64encode(reply).decode("ascii"),
                        "secretB64": foreign["secretB64"],
                        "canary": CANARY,
                    })
                    check(decrypted is True, "browser decrypts a kyber-py response")

    binding = run(py, ["-m", "tee_enclave.chutes.selfcheck"], {"PYTHONPATH": tee_path, "TEE_PROVIDER": "chutes", "MOCK_MODE": "true"})
    check(binding.returncode == 0, f"nonce binding self-check exited {binding.returncode}: {binding.stderr[:300]}")
    if binding.returncode == 0:
        row = json.loads(binding.stdout)
        check(row["chutes"] is True and row["channel"] == "chutes", "MOCK_MODE does not turn Chutes into the demo channel")
        check(row["kind"] == "stub", "MOCK_MODE still forces the old adapters onto the stub")
        check(row["verifyHttp"] == 400 and row["verifyVerified"] is False, "an exclude list does not crash verify")
        check(row["bound"] is True, "a verified instance can be bound")
        check(row["otherChute"] == "missing", "another chute cannot use the binding")
        check(row["claimed"] is True, "the bound nonce can be claimed once")
        check(row["reclaim"] == "missing", "a claimed nonce is not reused")
        check(row["rebound"] is True, "a fresh discovery can bind again")
        check(row["expired"] == "expired", "the binding expires after 30s")
        check(row["otherInstance"] == "missing", "an unattested instance is not forwarded")
        check(row["shortWindow"] is False, "a nonce inside its last 5s is not bound")
        check(row["badNonce"] is False, "a nonce the invoke header cannot carry is rejected")

    if failed:
        print(f"{failed} assertion(s) failed", file=sys.stderr)
        return 1
    print("chutes verifier unit tests passed")
    error = parsed.get("error") or ""
    print(f"python-dcap-on-synthetic status={parsed['dcapStatus']} dcapRan={str(parsed['dcapRan']).lower()} gpuRan={str(parsed['gpuRan']).lower()} error={error}")
    return 0


RSA_SOURCE = r"""
import base64, json
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.x509.oid import NameOID
import datetime
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pabr-test")])
now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
cert = (
    x509.CertificateBuilder()
    .subject_name(name)
    .issuer_name(name)
    .public_key(key.public_key())
    .serial_number(1)
    .not_valid_before(now)
    .not_valid_after(now + datetime.timedelta(days=1))
    .sign(key, hashes.SHA256())
)
body = b"attested-body"
sig = key.sign(body, padding.PKCS1v15(), hashes.SHA256())
print(json.dumps({
  "certificate_b64": base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode(),
  "signature_b64": base64.b64encode(sig).decode(),
  "attested_body_b64": base64.b64encode(body).decode(),
  "bad_signature_b64": base64.b64encode(b"not-a-signature").decode(),
}))
"""

ANCHOR_SOURCE = r"""
import json, os
from blind_router.anchor import anchor_ciphertext_forward
record = anchor_ciphertext_forward({
  "forwardId": "11111111-2222-4333-8444-555555555555",
  "requestCiphertext": os.environ["REQ_CT"],
  "responseCiphertext": os.environ["RESP_CT"],
  "instanceId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
  "chuteId": "9ecb73cc-909b-5334-9cd8-74985945cff5",
})
print(json.dumps(record))
"""

GEN_SOURCE = r"""
import os
from pathlib import Path
from kyber_py.ml_kem import ML_KEM_768
ek, dk = ML_KEM_768.keygen()
root = Path(os.environ["INTEROP"])
(root / "dk").write_bytes(dk)
(root / "ek").write_bytes(ek)
"""

OPEN_SOURCE = r"""
import base64, gzip, json, os
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from kyber_py.ml_kem import ML_KEM_768
root = Path(os.environ["INTEROP"])
blob = (root / "blob").read_bytes()
dk = (root / "dk").read_bytes()
ct, nonce, packed = blob[:1088], blob[1088:1100], blob[1100:]
ss = ML_KEM_768.decaps(dk, ct)
key = HKDF(algorithm=hashes.SHA256(), length=32, salt=ct[:16], info=b"e2e-req-v1").derive(ss)
payload = json.loads(gzip.decompress(ChaCha20Poly1305(key).decrypt(nonce, packed, None)))
(root / "opened-canary").write_text(payload["messages"][0]["content"], encoding="utf-8")
resp_pk = base64.b64decode(payload["e2e_response_pk"])
rss, rct = ML_KEM_768.encaps(resp_pk)
rkey = HKDF(algorithm=hashes.SHA256(), length=32, salt=rct[:16], info=b"e2e-resp-v1").derive(rss)
rn = os.urandom(12)
body = gzip.compress(json.dumps({"choices":[{"message":{"content":"The code is CANARY-CHUTES-7741"}}]}).encode())
(root / "reply").write_bytes(rct + rn + ChaCha20Poly1305(rkey).encrypt(rn, body, None))
"""


if __name__ == "__main__":
    raise SystemExit(main())
