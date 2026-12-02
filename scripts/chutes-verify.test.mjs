/**
 * Unit tests for the Chutes gate and the encrypted envelope.
 * A synthetic pass only proves the gate logic. It is not a DCAP result and not a live inference call.
 */
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ml_kem768 } from "@noble/post-quantum/ml-kem.js";
import { bytesToB64 } from "../shared/protocol.js";
import {
  chutesForwardRecord,
  compareChutesAnchor,
  debugDisabledFromAttributes,
  decideInstance,
  expectedReportData,
  extractReportDataHex,
} from "../shared/chutes-bind.js";
import { buildE2eeRequest, buildE2eeResponse, decryptE2eeResponse, openE2eeRequest } from "../shared/chutes-e2ee.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const canary = "CANARY-CHUTES-7741";
const venvPython = path.join(root, "tee-enclave-mock/.venv/bin/python");
const pythonBin = process.env.PYTHON || (fs.existsSync(venvPython) ? venvPython : "python3");
let failed = 0;

function assert(condition, message) {
  if (!condition) {
    failed += 1;
    console.error(`FAIL ${message}`);
  }
}

function quoteWith(reportHex) {
  const quote = new Uint8Array(700);
  quote.set(Buffer.from(reportHex, "hex"), 48 + 520);
  return quote;
}

function run(command, args, env, input) {
  return new Promise((resolve) => {
    const child = spawn(command, args, { env: { ...process.env, ...env }, cwd: root });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
    }, 30000);
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code, stdout, stderr });
    });
    if (input) child.stdin.end(input);
    else child.stdin.end();
  });
}

const nonce = "ab".repeat(32);
const keys = ml_kem768.keygen();
const pubkey = bytesToB64(keys.publicKey);
const expected = await expectedReportData(nonce, pubkey);
const viaNode = crypto.createHash("sha256").update(`${nonce}${pubkey}`, "utf8").digest("hex");
assert(expected === viaNode, "report_data hash is SHA256 of the nonce string plus the base64 string");
const decodedHash = crypto.createHash("sha256").update(Buffer.concat([Buffer.from(nonce, "utf8"), Buffer.from(keys.publicKey)])).digest("hex");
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
  quoteBytes: quote,
  dcapRan: true,
  dcapStatus: "UpToDate",
  debugDisabled: true,
  gpuRan: true,
  gpuOk: true,
  rsa: "passed",
};
const passed = await decideInstance(base);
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
  const verdict = await decideInstance({ ...base, ...patch });
  assert(verdict.accepted === false && verdict.reasons.includes(reason), `${reason} must fail closed`);
}
const mismatch = await decideInstance({ ...base, quoteBytes: quoteWith("11".repeat(32)) });
assert(mismatch.accepted === false && mismatch.reasons.includes("report-data-mismatch"), "substituted quote is rejected");
const shape = await decideInstance({
  ...base,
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
assert(!Buffer.from(sealed.blob).includes(Buffer.from(canary)), "request blob does not contain the canary");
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
} catch {
  streamRejected = true;
}
assert(streamRejected, "stream true is rejected");

const verifier = path.join(root, "tee-enclave-mock/src/chutes/verify_evidence.py");
const quoteB64 = Buffer.from(quote).toString("base64");
const extracted = await run(pythonBin, [verifier], {}, JSON.stringify({ quote_b64: quoteB64, expected_report_data: expected, gpu_evidence: [] }));
const parsed = JSON.parse(extracted.stdout);
assert(parsed.reportDataFromQuote === expected && parsed.bindingMatch === true, "python extracts the same report_data");
assert(parsed.dcapRan === true && parsed.dcapStatus !== "UpToDate" && parsed.dcapStatus !== "not-installed", `synthetic quote is not a DCAP pass (status=${parsed.dcapStatus})`);
assert(parsed.rsa === "absent", "missing RSA material is absent, not a pass");
assert(parsed.gpuRan === false, "empty GPU evidence does not count as run");

const rsaMaterials = await run(
  pythonBin,
  ["-c", `
import base64, json
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.x509.oid import NameOID
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pabr-test")])
cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(__import__("datetime").datetime.utcnow()).not_valid_after(__import__("datetime").datetime.utcnow()+__import__("datetime").timedelta(days=1)).sign(key, hashes.SHA256())
body = b"attested-body"
sig = key.sign(body, padding.PKCS1v15(), hashes.SHA256())
print(json.dumps({
  "certificate_b64": base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode(),
  "signature_b64": base64.b64encode(sig).decode(),
  "attested_body_b64": base64.b64encode(body).decode(),
  "bad_signature_b64": base64.b64encode(b"not-a-signature").decode(),
}))
`],
);
const material = JSON.parse(rsaMaterials.stdout);
const rsaOk = JSON.parse((await run(pythonBin, [verifier], {}, JSON.stringify({
  quote_b64: quoteB64,
  expected_report_data: expected,
  gpu_evidence: [],
  certificate_b64: material.certificate_b64,
  signature_b64: material.signature_b64,
  attested_body_b64: material.attested_body_b64,
}))).stdout);
assert(rsaOk.rsa === "passed", "RSA possession check accepts a real signature");
const rsaBad = JSON.parse((await run(pythonBin, [verifier], {}, JSON.stringify({
  quote_b64: quoteB64,
  expected_report_data: expected,
  gpu_evidence: [],
  certificate_b64: material.certificate_b64,
  signature_b64: material.bad_signature_b64,
  attested_body_b64: material.attested_body_b64,
}))).stdout);
assert(rsaBad.rsa === "failed", "a bad RSA signature is a failure");

const secret = "cpk_test-not-a-secret";
const refused = await run("node", ["blind-router/src/index.js"], { CHUTES_API_KEY: secret, PORT: "0" });
assert(refused.code === 1, "router exits when it sees a Chutes key");
assert(!refused.stdout.includes(secret) && !refused.stderr.includes(secret), "router refusal does not log the key");
const leaked = await run("node", ["blind-router/src/index.js"], { OTHER_VALUE: "prefix-cpk_hidden-suffix", PORT: "0" });
assert(leaked.code === 1 && !leaked.stderr.includes("cpk_hidden") && !leaked.stdout.includes("cpk_hidden"), "a cpk_ value in any variable is refused quietly");

const ledgerDir = fs.mkdtempSync(path.join(os.tmpdir(), "pabr-anchor-"));
process.env.ANCHOR_LEDGER = path.join(ledgerDir, "ledger.json");
const { anchorCiphertextForward } = await import("../blind-router/src/anchor.js");
const requestCiphertext = Buffer.from(sealed.blob).toString("base64");
const responseCiphertext = Buffer.from(reply).toString("base64");
const anchor = await anchorCiphertextForward({
  forwardId: "11111111-2222-4333-8444-555555555555",
  requestCiphertext,
  responseCiphertext,
  instanceId: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
  chuteId: "9ecb73cc-909b-5334-9cd8-74985945cff5",
});
const ledger = fs.readFileSync(process.env.ANCHOR_LEDGER, "utf8");
assert(!ledger.includes(canary) && !ledger.includes(requestCiphertext.slice(0, 48)), "ledger stores neither plaintext nor ciphertext");
const record = chutesForwardRecord({
  forwardId: "11111111-2222-4333-8444-555555555555",
  requestSha256: crypto.createHash("sha256").update(requestCiphertext).digest("hex"),
  responseSha256: crypto.createHash("sha256").update(responseCiphertext).digest("hex"),
  instanceId: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
  chuteId: "9ecb73cc-909b-5334-9cd8-74985945cff5",
});
assert((await compareChutesAnchor(record, anchor)) === "verified", "ciphertext anchor verifies");
assert((await compareChutesAnchor(record, { ...anchor, receiptSha256: "ab".repeat(32) })) === "mismatch", "flipped anchor digest is a mismatch");

const pyKem = await run(pythonBin, ["-c", "from kyber_py.ml_kem import ML_KEM_768"]);
assert(pyKem.code === 0, `kyber-py ML-KEM-768 imports with ${pythonBin}`);
const interopDir = fs.mkdtempSync(path.join(os.tmpdir(), "pabr-e2ee-"));
const generated = await run(
  pythonBin,
  ["-c", `from kyber_py.ml_kem import ML_KEM_768\nek, dk = ML_KEM_768.keygen()\nopen(${JSON.stringify(path.join(interopDir, "dk"))}, "wb").write(dk)\nopen(${JSON.stringify(path.join(interopDir, "ek"))}, "wb").write(ek)`],
);
assert(generated.code === 0, "kyber-py keygen for interop");
const foreignPk = bytesToB64(new Uint8Array(fs.readFileSync(path.join(interopDir, "ek"))));
const foreignSeal = await buildE2eeRequest(foreignPk, {
  model: "google/gemma-4-31B-turbo-TEE",
  stream: false,
  messages: [{ role: "user", content: canary }],
});
fs.writeFileSync(path.join(interopDir, "blob"), foreignSeal.blob);
const openedByPython = await run(
  pythonBin,
  ["-c", `
import base64, gzip, json, os
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from kyber_py.ml_kem import ML_KEM_768
root = ${JSON.stringify(interopDir)}
blob = open(root + "/blob", "rb").read()
dk = open(root + "/dk", "rb").read()
ct, nonce, packed = blob[:1088], blob[1088:1100], blob[1100:]
ss = ML_KEM_768.decaps(dk, ct)
key = HKDF(algorithm=hashes.SHA256(), length=32, salt=ct[:16], info=b"e2e-req-v1").derive(ss)
payload = json.loads(gzip.decompress(ChaCha20Poly1305(key).decrypt(nonce, packed, None)))
open(root + "/opened-canary", "w").write(payload["messages"][0]["content"])
resp_pk = base64.b64decode(payload["e2e_response_pk"])
rss, rct = ML_KEM_768.encaps(resp_pk)
rkey = HKDF(algorithm=hashes.SHA256(), length=32, salt=rct[:16], info=b"e2e-resp-v1").derive(rss)
rn = os.urandom(12)
body = gzip.compress(json.dumps({"choices":[{"message":{"content":"The code is CANARY-CHUTES-7741"}}]}).encode())
open(root + "/reply", "wb").write(rct + rn + ChaCha20Poly1305(rkey).encrypt(rn, body, None))
`],
);
if (openedByPython.code !== 0) {
  assert(false, `kyber-py could not open a browser-shaped request: ${openedByPython.stderr.slice(0, 400)}`);
} else {
  assert(fs.readFileSync(path.join(interopDir, "opened-canary"), "utf8") === canary, "kyber-py recovered the canary");
  const foreignReply = await decryptE2eeResponse(
    new Uint8Array(fs.readFileSync(path.join(interopDir, "reply"))),
    foreignSeal.responseSecretKey,
  );
  assert(foreignReply.choices[0].message.content.includes(canary), "browser decrypts a kyber-py response");
}

process.env.TEE_PROVIDER = "chutes";
process.env.MOCK_MODE = "true";
const { isChutesProvider, resolveChannel, resolveInferenceMode } = await import("../tee-enclave-mock/src/mode.js");
assert(isChutesProvider() && resolveChannel().channel === "chutes", "MOCK_MODE does not turn Chutes into the demo channel");
assert(resolveInferenceMode().kind === "stub", "MOCK_MODE still forces the old adapters onto the stub");

const { bindVerifiedInvocation, claimVerifiedInvocation, verifyChutesChannel } = await import("../tee-enclave-mock/src/chutes/session.js");
const verifyRefused = await verifyChutesChannel("zz", ["kept-id", 12, null]);
assert(verifyRefused.http === 400 && verifyRefused.body.verified === false, "an exclude list does not crash verify");
const chute = "11111111-2222-4333-8444-555555555555";
const instance = "47fad95b-1111-4111-8111-111111111111";
const other = "00000000-0000-4000-8000-000000000099";
const now = 1_700_000_000_000;
assert(
  bindVerifiedInvocation({ chuteId: chute, instanceId: instance, nonce: "nonce_token_ok", expiresAtMs: now + 60_000 }, now),
  "a verified instance can be bound",
);
assert(claimVerifiedInvocation("other-chute", instance, now + 1000).reason === "missing", "another chute cannot use the binding");
const claimed = claimVerifiedInvocation(chute, instance, now + 1000);
assert(claimed.ok === true, "the bound nonce can be claimed once");
assert(claimVerifiedInvocation(chute, instance, now + 1000).reason === "missing", "a claimed nonce is not reused");
assert(
  bindVerifiedInvocation({ chuteId: chute, instanceId: instance, nonce: "second_nonce_ok", expiresAtMs: now + 60_000 }, now),
  "a fresh discovery can bind again",
);
assert(claimVerifiedInvocation(chute, instance, now + 31_000).reason === "expired", "the binding expires after 30s");
assert(claimVerifiedInvocation(chute, other, now).reason === "missing", "an unattested instance is not forwarded");
assert(
  bindVerifiedInvocation({ chuteId: chute, instanceId: instance, nonce: "short_nonce_ok", expiresAtMs: now + 1000 }, now) === false,
  "a nonce inside its last 5s is not bound",
);
assert(
  bindVerifiedInvocation({ chuteId: chute, instanceId: instance, nonce: "bad nonce", expiresAtMs: now + 60_000 }, now) === false,
  "a nonce the invoke header cannot carry is rejected",
);

if (failed) {
  console.error(`${failed} assertion(s) failed`);
  process.exit(1);
}
console.log("chutes verifier unit tests passed");
console.log(`python-dcap-on-synthetic status=${parsed.dcapStatus} dcapRan=${parsed.dcapRan} gpuRan=${parsed.gpuRan} error=${parsed.error || ""}`);
