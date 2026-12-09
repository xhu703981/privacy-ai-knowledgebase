"""Browser Web Crypto against the Python router and enclave.

Prints one JSON object. Does not print the question.
The seal, open, and receipt check run in Chrome against shared/protocol.js.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

SOURCE = r"""
const router = arg.router;
const tee = arg.tee;
const pin = arg.pin;
const canary = arg.canary;
const apiKey = arg.apiKey;
const {
  b64ToBytes, generateEphemeral, openSeal, payloadBytes,
  REQUEST_INFO, RESPONSE_INFO, seal, sha256Hex, verifyAttestation, verifyReceipt,
} = mods.protocol;
const report = await (await fetch(`${tee}/v1/attestation`)).json();
const verified = await verifyAttestation(report, pin);
if (!verified.ok) {
  return { exitCode: 1, body: { ok: false, stage: "attestation", reason: verified.reason } };
}
const ephemeral = await generateEphemeral();
const inner = { messages: [{ role: "user", content: canary }], model: "local-stub" };
const sealed = await seal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(report.encryptionPublicKey),
  payload: inner,
  aadBytes: ephemeral.publicRaw,
  infoLabel: REQUEST_INFO,
});
const response = await fetch(`${router}/v1/chat/completions`, {
  method: "POST",
  headers: { Authorization: `Bearer ${apiKey}`, "Content-Type": "application/json" },
  body: JSON.stringify({
    stream: false,
    model: "local-stub",
    ephemeralPublicKey: ephemeral.publicB64,
    nonce: sealed.nonce,
    messages: sealed.ciphertext,
  }),
});
const body = await response.json();
if (!response.ok) {
  return { exitCode: 1, body: { ok: false, stage: "router", status: response.status, error: body.error || "" } };
}
const opened = await openSeal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(report.encryptionPublicKey),
  nonceB64: body.nonce,
  ciphertextB64: body.ciphertext,
  aadBytes: ephemeral.publicRaw,
  infoLabel: RESPONSE_INFO,
});
const receipt = await verifyReceipt(body.receipt, pin, {
  promptSha256: await sha256Hex(payloadBytes(inner)),
  completionSha256: await sha256Hex(opened.content),
});
return {
  exitCode: 0,
  body: {
    ok: response.ok && String(opened.content || "").includes(canary) && Boolean(body.receipt && body.receipt.signature),
    status: response.status,
    quote: body.receipt ? "present" : "missing",
    quoteFormat: (report.quote && report.quote.format) || "",
    anchor: response.headers.get("x-anchor-status") || "",
    anchorMode: response.headers.get("x-anchor-mode") || "",
    includesCanary: String(opened.content || "").includes(canary),
    receiptSignature: Boolean(body.receipt && body.receipt.signature),
    receiptChecked: receipt.ok,
    holdsDemoKey: Boolean(report.encryptionPublicKey),
  },
};
"""


def main() -> int:
    pin_path = os.environ.get("PIN_FILE")
    if not pin_path:
        print(json.dumps({"ok": False, "stage": "pin", "reason": "PIN_FILE is unset"}))
        return 1
    pin = json.loads(Path(pin_path).read_text(encoding="utf-8"))
    with JsHost() as host:
        result = host.call(
            SOURCE,
            {
                "router": os.environ.get("ROUTER_URL"),
                "tee": os.environ.get("TEE_URL"),
                "pin": pin,
                "canary": os.environ.get("CANARY") or "CANARY-PYPORT-4419",
                "apiKey": os.environ.get("DEMO_API_KEY") or "sk-demo-blind-router",
            },
        )
    print(json.dumps(result["body"]))
    return int(result["exitCode"])


if __name__ == "__main__":
    raise SystemExit(main())
