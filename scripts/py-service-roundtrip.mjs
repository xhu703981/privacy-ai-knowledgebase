/**
 * Browser Web Crypto against the Python router and enclave.
 * Prints one JSON object. Does not print the question.
 */
import {
  b64ToBytes,
  generateEphemeral,
  openSeal,
  payloadBytes,
  REQUEST_INFO,
  RESPONSE_INFO,
  seal,
  sha256Hex,
  verifyAttestation,
  verifyReceipt,
} from "../shared/protocol.js";
import fs from "node:fs";

const router = process.env.ROUTER_URL;
const tee = process.env.TEE_URL;
const pin = JSON.parse(fs.readFileSync(process.env.PIN_FILE, "utf8"));
const canary = process.env.CANARY || "CANARY-PYPORT-4419";
const apiKey = process.env.DEMO_API_KEY || "sk-demo-blind-router";

const report = await (await fetch(`${tee}/v1/attestation`)).json();
const verified = await verifyAttestation(report, pin);
if (!verified.ok) {
  console.log(JSON.stringify({ ok: false, stage: "attestation", reason: verified.reason }));
  process.exit(1);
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
  headers: {
    Authorization: `Bearer ${apiKey}`,
    "Content-Type": "application/json",
  },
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
  console.log(JSON.stringify({ ok: false, stage: "router", status: response.status, error: body.error || "" }));
  process.exit(1);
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
console.log(
  JSON.stringify({
    ok: response.ok && String(opened.content || "").includes(canary) && body.receipt?.signature,
    status: response.status,
    quote: body.receipt ? "present" : "missing",
    quoteFormat: report.quote?.format || "",
    anchor: response.headers.get("x-anchor-status") || "",
    anchorMode: response.headers.get("x-anchor-mode") || "",
    includesCanary: String(opened.content || "").includes(canary),
    receiptSignature: Boolean(body.receipt?.signature),
    receiptChecked: receipt.ok,
    holdsDemoKey: Boolean(report.encryptionPublicKey),
  }),
);
