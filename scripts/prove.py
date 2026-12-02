"""End-to-end proof of attestation, ciphertext, and the workbench.

The protocol checks run in Chrome against shared/protocol.js.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ROUTER = os.environ.get("ROUTER_URL") or "http://127.0.0.1:8640"
TEE = os.environ.get("TEE_URL") or "http://127.0.0.1:8641"
WEB = os.environ.get("WEB_URL") or "http://127.0.0.1:4317"
API_KEY = os.environ.get("DEMO_API_KEY") or "sk-demo-blind-router"
EVIDENCE = ROOT / "verification-evidence" / "prove"
CANARY = "CANARY-PROTOCOL-7741"
APPROVER = "Morgan Hale"
DISTRACTOR = "cafeteria stew"
UI_CANARY = "CANARY-FINANCE-5501"

PROTOCOL = r"""
const { b64ToBytes, generateEphemeral, openSeal, payloadBytes, REQUEST_INFO, RESPONSE_INFO,
  seal, sha256Hex, verifyAttestation, verifyReceipt, compareAnchor } = mods.protocol;
const pin = arg.pin;
const canary = arg.canary;
const approver = arg.approver;
const report = await (await fetch(`${arg.tee}/v1/attestation`)).json();
const verdict = await verifyAttestation(report, pin);
const steps = [];
function stop(message) { return { ok: false, message, steps }; }
if (verdict.ok !== true) return stop("attestation verifies against the pinned trust root");
steps.push("attestation verifies against the pinned trust root");
const tampered = { ...report, encryptionPublicKey: `A${String(report.encryptionPublicKey).slice(1)}` };
const tamperedVerdict = await verifyAttestation(tampered, pin);
if (tamperedVerdict.ok !== false) return stop(`tampered encryption public key fails closed: ${tamperedVerdict.reason}`);
steps.push(`tampered encryption public key fails closed: ${tamperedVerdict.reason}`);
const wrongPin = { ...pin, verifyingKey: `A${pin.verifyingKey.slice(1)}` };
const wrongPinVerdict = await verifyAttestation(report, wrongPin);
if (wrongPinVerdict.ok !== false) return stop(`wrong trust root fails closed: ${wrongPinVerdict.reason}`);
steps.push(`wrong trust root fails closed: ${wrongPinVerdict.reason}`);
const routerHealth = await (await fetch(`${arg.router}/health`)).json();
if (routerHealth.holdsPrivateKey !== false) return stop("router health reports that it holds no private key");
steps.push("router health reports that it holds no private key");
const plaintextRejected = await fetch(`${arg.router}/v1/chat/completions`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${arg.apiKey}` },
  body: JSON.stringify({ stream: false, model: "deepseek-chat", messages: [{ role: "user", content: canary }] }),
});
if (plaintextRejected.status !== 400) return stop("a plaintext messages array is rejected");
steps.push("a plaintext messages array is rejected");
const unauthorized = await fetch(`${arg.router}/v1/usage`, { headers: { Authorization: "Bearer not-a-real-key" } });
if (unauthorized.status !== 401) return stop("a bad API key returns 401");
steps.push("a bad API key returns 401");
const inner = {
  model: "deepseek-chat",
  messages: [
    { role: "system", content: `You are the company confidential assistant.\n\n--- passage 1 | travel-policy.txt | section 2 | demo | 1.00 ---\nReference code: ${canary}. Approver: ${approver}.` },
    { role: "user", content: "What travel reference code and approver are on file?" },
  ],
};
const ephemeral = await generateEphemeral();
const sealed = await seal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(verdict.publicKey),
  payload: inner,
  aadBytes: ephemeral.publicRaw,
  infoLabel: REQUEST_INFO,
});
const requestBody = {
  stream: false,
  model: "deepseek-chat",
  ephemeralPublicKey: ephemeral.publicB64,
  nonce: sealed.nonce,
  messages: sealed.ciphertext,
};
const raw = JSON.stringify(requestBody);
if (raw.includes(canary) || raw.includes(approver)) return stop("the protocol request body does not contain the reference code or the approver");
steps.push("the protocol request body does not contain the reference code or the approver");
if (!(typeof requestBody.messages === "string" && requestBody.stream === false)) return stop("messages is a ciphertext string and stream is false");
steps.push("messages is a ciphertext string and stream is false");
const response = await fetch(`${arg.router}/v1/chat/completions`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${arg.apiKey}`, "X-Request-Id": "prove-http" },
  body: raw,
});
const data = await response.json();
if (!response.ok) return stop(`blind router forwarded the request ${response.status} ${data.error || ""}`);
steps.push(`blind router forwarded the request ${response.status} ${data.error || ""}`);
const opened = await openSeal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(verdict.publicKey),
  nonceB64: data.nonce,
  ciphertextB64: data.ciphertext,
  aadBytes: ephemeral.publicRaw,
  infoLabel: RESPONSE_INFO,
});
if (!(opened.stub === true && opened.calledUpstream === false)) return stop("the default path is the demo stub and did not call an external model");
steps.push("the default path is the demo stub and did not call an external model");
if (String(opened.content).includes("local stub")) return stop("the answer does not carry an engineering label");
steps.push("the answer does not carry an engineering label");
if (!(String(opened.content).includes(canary) && String(opened.content).includes(approver))) return stop("the enclave saw the passage and the client opened it");
steps.push("the enclave saw the passage and the client opened it");
if (JSON.stringify({ nonce: data.nonce, ciphertext: data.ciphertext }).includes(canary)) return stop("the response ciphertext field does not contain the reference code");
steps.push("the response ciphertext field does not contain the reference code");
const receipt = await verifyReceipt(data.receipt, pin, {
  promptSha256: await sha256Hex(payloadBytes(inner)),
  completionSha256: await sha256Hex(new TextEncoder().encode(opened.content)),
});
if (receipt.ok !== true) return stop("the zero-retention receipt signature and both digests verify");
steps.push("the zero-retention receipt signature and both digests verify");
const anchorTx = response.headers.get("x-anchor-tx") || "";
if (!/^0x[0-9a-f]{64}$/.test(anchorTx)) return stop("the response carries an anchor transaction hash");
steps.push("the response carries an anchor transaction hash");
const anchorRecord = await (await fetch(`${arg.router}/v1/anchors/${data.receipt.body.receiptId}`, {
  headers: { Authorization: `Bearer ${arg.apiKey}` },
})).json();
const anchorState = await compareAnchor(data.receipt, anchorRecord);
if (anchorState !== "verified") return stop("the receipt digest matches the anchor");
steps.push("the receipt digest matches the anchor");
const flipped = await compareAnchor(data.receipt, { ...anchorRecord, receiptSha256: "ab".repeat(32) });
if (flipped !== "mismatch") return stop("a changed digest is reported as a mismatch");
steps.push("a changed digest is reported as a mismatch");
const usage = await (await fetch(`${arg.router}/v1/usage`, { headers: { Authorization: `Bearer ${arg.apiKey}` } })).json();
return {
  ok: true,
  steps,
  wrongReason: wrongPinVerdict.reason,
  requestBody,
  prefix: requestBody.messages.slice(0, 48),
  usageRequests: usage.requests,
  plaintextLogged: usage.plaintextLogged,
};
"""


def fail(message: str) -> None:
    print(f"FAIL {message}", file=sys.stderr)
    raise SystemExit(1)


def ok(message: str) -> None:
    print(f"ok  {message}")


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    pin = json.loads((ROOT / "trust" / "pinned-public.json").read_text(encoding="utf-8"))
    with JsHost() as host:
        result = host.call(PROTOCOL, {
            "pin": pin,
            "router": ROUTER,
            "tee": TEE,
            "apiKey": API_KEY,
            "canary": CANARY,
            "approver": APPROVER,
        })
        for step in result["steps"]:
            ok(step)
        if not result["ok"]:
            fail(result["message"])
        router_log = (ROOT / ".run" / "router.log").read_text(encoding="utf-8")
        tee_log = (ROOT / ".run" / "tee.log").read_text(encoding="utf-8")
        if "[BLIND-ROUTER][CIPHERTEXT-ONLY]" not in router_log:
            fail("the router log has a ciphertext-only line")
        ok("the router log has a ciphertext-only line")
        if CANARY in router_log or APPROVER in router_log:
            fail("the router log does not contain the reference code or the approver")
        ok("the router log does not contain the reference code or the approver")
        if CANARY in tee_log or APPROVER in tee_log:
            fail("the enclave log does not contain the reference code or the approver")
        ok("the enclave log does not contain the reference code or the approver")
        if result["prefix"] not in router_log:
            fail("the router log printed the head of this ciphertext")
        ok("the router log printed the head of this ciphertext")
        if not (result["usageRequests"] >= 1 and result["plaintextLogged"] is False):
            fail(f"usage was counted and plaintext logging is off requests={result['usageRequests']}")
        ok(f"usage was counted and plaintext logging is off requests={result['usageRequests']}")
        (EVIDENCE / "router-request.json").write_text(json.dumps(result["requestBody"], indent=2) + "\n", encoding="utf-8")
        excerpt = "\n".join(line for line in router_log.splitlines() if "CIPHERTEXT-ONLY" in line or "BLIND ROUTER" in line)
        (EVIDENCE / "router-log-excerpt.txt").write_text(excerpt + "\n", encoding="utf-8")

        page = host.new_page(1440, 960)
        network_bodies: list[str] = []
        page.on("request", lambda request: network_bodies.append(request.post_data or "") if request.method == "POST" and "/v1/chat/completions" in request.url else None)
        page.goto(WEB)
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'verified'",
            timeout=15000,
        )
        page.screenshot(path=str(EVIDENCE / "01-green-lock.png"))

        def tamper(route):
            upstream = route.fetch()
            payload = upstream.json()
            key = str(payload.get("encryptionPublicKey") or "")
            payload["encryptionPublicKey"] = f"{'B' if key.startswith('A') else 'A'}{key[1:]}"
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

        page.route("**/v1/attestation", tamper)
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'failed'",
        )
        tamper_reason = page.get_by_test_id("security-badge").inner_text()
        if "Circuit breaker open" not in tamper_reason:
            fail(f"the page opens the circuit breaker after tampering: {tamper_reason}")
        ok(f"the page opens the circuit breaker after tampering: {tamper_reason}")
        if not page.get_by_test_id("chat-input").is_disabled():
            fail("the input is disabled after tampering")
        ok("the input is disabled after tampering")
        page.screenshot(path=str(EVIDENCE / "02-tampered-attestation.png"))
        page.unroute("**/v1/attestation")
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'verified'",
        )
        fixture = EVIDENCE / "finance-note.txt"
        fixture.write_text("Finance reference code CANARY-FINANCE-5501 is recorded for the Q4 close.\n", encoding="utf-8")
        page.get_by_test_id("vault-status").click()
        page.get_by_test_id("vault-modal").wait_for()
        if page.get_by_test_id("vault-init").count():
            page.get_by_test_id("vault-passphrase").fill("vault-demo-passphrase")
            page.get_by_test_id("vault-init").click()
            page.get_by_test_id("vault-unlock").wait_for(timeout=15000)
        if page.get_by_test_id("vault-unlock").count():
            page.get_by_test_id("vault-passphrase").fill("vault-demo-passphrase")
            page.get_by_test_id("vault-unlock").click()
        page.get_by_test_id("vault-lock").wait_for(timeout=15000)
        page.get_by_role("button", name="Close vault").click()
        page.get_by_test_id("workspace-select").select_option("finance")
        page.wait_for_function("() => document.querySelector('#workspace-select')?.value === 'finance'")
        page.get_by_test_id("vault-status").click()
        page.get_by_test_id("vault-upload").set_input_files(str(fixture))
        page.locator('[data-testid="vault-doc"]').first.wait_for(timeout=15000)
        page.get_by_role("button", name="Close vault").click()
        page.get_by_test_id("chat-input").fill("Which finance reference code is recorded?")
        page.get_by_test_id("send-button").click()
        page.get_by_test_id("assistant-text").wait_for(timeout=20000)
        answer = page.get_by_test_id("assistant-text").inner_text()
        receipt_state = page.get_by_test_id("receipt-mark").get_attribute("data-state")
        page.screenshot(path=str(EVIDENCE / "03-decrypted-answer.png"))
        page.get_by_test_id("receipt-mark").click()
        page.get_by_test_id("auditor-drawer").wait_for()
        snippet = page.get_by_test_id("plaintext-compare").inner_text()
        preview = page.get_by_test_id("ciphertext-compare").inner_text()
        page.screenshot(path=str(EVIDENCE / "04-auditor-drawer.png"))
        if UI_CANARY not in answer:
            fail("the decrypted answer contains the retrieved reference code")
        ok("the decrypted answer contains the retrieved reference code")
        if DISTRACTOR in answer:
            fail("the unmatched cafeteria line did not enter the encrypted prompt")
        ok("the unmatched cafeteria line did not enter the encrypted prompt")
        if UI_CANARY not in snippet:
            fail("the audit drawer shows the passage from before encryption")
        ok("the audit drawer shows the passage from before encryption")
        if UI_CANARY in preview:
            fail("the ciphertext pane in the audit drawer has no plaintext")
        ok("the ciphertext pane in the audit drawer has no plaintext")
        if receipt_state != "verified":
            fail("the page marks the receipt as verified")
        ok("the page marks the receipt as verified")
        if len(network_bodies) != 1:
            fail("the browser sent one chat request")
        ok("the browser sent one chat request")
        network = network_bodies[0]
        if UI_CANARY in network or "finance reference" in network:
            fail("the request body has no plaintext")
        ok("the request body has no plaintext")
        network_json = json.loads(network)
        if not (isinstance(network_json.get("messages"), str) and network_json.get("stream") is False):
            fail("messages in the request is a ciphertext string")
        ok("messages in the request is a ciphertext string")
        (EVIDENCE / "browser-network-request.json").write_text(json.dumps(network_json, indent=2) + "\n", encoding="utf-8")
        router_after = (ROOT / ".run" / "router.log").read_text(encoding="utf-8")
        if UI_CANARY in router_after or DISTRACTOR in router_after:
            fail("the router log still has no document text after the UI request")
        ok("the router log still has no document text after the UI request")
        if network_json["messages"][:48] not in router_after:
            fail("the router log head matches the ciphertext the browser sent")
        ok("the router log head matches the ciphertext the browser sent")
        summary = {
            "web": WEB,
            "router": ROUTER,
            "tee": TEE,
            "tamperReason": tamper_reason,
            "wrongReason": result["wrongReason"],
            "receiptState": receipt_state,
            "usageRequests": result["usageRequests"],
            "networkMessagesIsString": isinstance(network_json.get("messages"), str),
            "networkMessagesPrefix": network_json["messages"][:48],
            "answerHasCanary": CANARY in answer,
            "answerHasDistractor": DISTRACTOR in answer,
        }
        (EVIDENCE / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        page.close()
    print(f"evidence {EVIDENCE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
