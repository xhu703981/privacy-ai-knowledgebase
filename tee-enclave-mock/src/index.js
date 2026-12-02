/**
 * tee-enclave-mock
 *
 * This process is the upstream confidential inference node. In the demo it is an ordinary Node process.
 * The layout matches a real TEE: the private key appears only here, attestation is signed here, and ciphertext is opened here.
 *
 * The blind router does not have these keys. Compare blind-router/src/index.js:
 * that process refuses TEE_KEY_SEED and does not import this file.
 */
import express from "express";
import fs from "node:fs";
import crypto from "node:crypto";
import { loadKeys } from "./keys.js";
import { complete } from "./adapters/inference.js";
import { isChutesProvider, resolveChannel, resolveInferenceMode } from "./mode.js";
import { chutesKeyConfigured } from "./chutes/key.js";
import { invokeChutesCiphertext, verifyChutesChannel } from "./chutes/session.js";
import { fetchRemoteAttestation } from "./remote-attestation.js";
import {
  importX25519PrivatePkcs8,
  importEd25519PrivatePkcs8,
  generateEphemeral,
  seal,
  openSeal,
  signBytes,
  sha256Hex,
  canonicalJson,
  payloadBytes,
  bytesToB64,
  b64ToBytes,
  REQUEST_INFO,
  RESPONSE_INFO,
} from "../../shared/protocol.js";

const PORT = Number(process.env.PORT || 8641);
const keys = loadKeys();
const xPriv = await importX25519PrivatePkcs8(keys.x25519Pkcs8);
const edPriv = await importEd25519PrivatePkcs8(keys.ed25519Pkcs8);

const pinPath = process.env.PIN_FILE;
if (pinPath && fs.existsSync(pinPath)) {
  const pin = JSON.parse(fs.readFileSync(pinPath, "utf8"));
  const same =
    pin.encryptionPublicKey === keys.encryptionPublicKey &&
    pin.verifyingKey === keys.verifyingKey &&
    pin.mrEnclave === keys.mrEnclave &&
    pin.hardwareFingerprint === keys.hardwareFingerprint;
  if (!same) {
    console.warn(
      "[TEE][PIN-MISMATCH] The public key derived from TEE_KEY_SEED does not match trust/pinned-public.json. The browser will fail closed. Run node scripts/derive-trust.mjs and rebuild the frontend.",
    );
  } else {
    console.log("[TEE] Public key matches the pinned trust root in this repository.");
  }
}

// Boot check: seal a probe with an ephemeral key and open it with the enclave private key. The probe plaintext is not logged.
const probe = await generateEphemeral();
const probeSeal = await seal({
  myPrivateKey: probe.privateKey,
  theirPublicRaw: b64ToBytes(keys.encryptionPublicKey),
  payload: { probe: "boot" },
  aadBytes: probe.publicRaw,
  infoLabel: REQUEST_INFO,
});
const probeOpen = await openSeal({
  myPrivateKey: xPriv,
  theirPublicRaw: probe.publicRaw,
  nonceB64: probeSeal.nonce,
  ciphertextB64: probeSeal.ciphertext,
  aadBytes: probe.publicRaw,
  infoLabel: REQUEST_INFO,
});
if (probeOpen.probe !== "boot") {
  console.error("[TEE] Boot check failed: the hybrid encryption round trip did not restore the probe.");
  process.exit(1);
}
console.log("[TEE] Boot check passed: X25519 + HKDF-SHA256 + AES-256-GCM round trip succeeded. Probe plaintext was not logged.");
const bootChannel = resolveChannel();
if (bootChannel.channel === "chutes") {
  console.log("[TEE][CHUTES] Chutes channel is on. The demo enclave public key is not used for encryption, and /v1/inference refuses to decrypt.");
  console.log(`[TEE][CHUTES] model=${bootChannel.model} keyConfigured=${chutesKeyConfigured()} key material is not logged`);
} else {
  console.log(`[TEE] Encryption public key ${keys.encryptionPublicKey}`);
  console.log(`[TEE] Hardware fingerprint ${keys.hardwareFingerprint}`);
}
const bootMode = resolveInferenceMode();
console.log(
  `[TEE] MOCK_MODE=${process.env.MOCK_MODE ?? "(unset)"} channel=${bootChannel.channel} inference=${bootChannel.channel === "chutes" ? "chutes" : bootMode.kind} provider=${bootChannel.provider}`,
);

let remoteAttestationPromise;
function remoteAttestation() {
  if (!remoteAttestationPromise) remoteAttestationPromise = fetchRemoteAttestation();
  return remoteAttestationPromise;
}

async function buildAttestation() {
  const issuedAt = new Date();
  const expiresAt = new Date(issuedAt.getTime() + 7 * 24 * 60 * 60 * 1000);
  const body = {
    version: "1.0",
    type: "mock-tee-attestation",
    provider: "tee-enclave-mock",
    teeType: "MOCK_TDX",
    mrEnclave: keys.mrEnclave,
    mrSigner: keys.mrSigner,
    hardwareFingerprint: keys.hardwareFingerprint,
    measurementDescriptor: keys.measurementDescriptor,
    signerDescriptor: keys.signerDescriptor,
    encryptionAlgorithm: "X25519-HKDF-SHA256-AES-256-GCM",
    encryptionPublicKey: keys.encryptionPublicKey,
    verifyingKey: keys.verifyingKey,
    reportData: await sha256Hex(`${keys.encryptionPublicKey}|${keys.mrEnclave}`),
    issuedAt: issuedAt.toISOString(),
    expiresAt: expiresAt.toISOString(),
    reportId: crypto.randomUUID(),
    // The encryption channel stays on the pinned mock-v1. Remote attestation is extra status and does not turn the shield off.
    quote: {
      format: "mock-v1",
      body: "REPLACE_WITH_DCAP_OR_PHALA_QUOTE",
    },
    remoteAttestation: await remoteAttestation(),
  };
  const signature = await signBytes(edPriv, new TextEncoder().encode(canonicalJson(body)));
  return { ...body, signature: bytesToB64(signature) };
}

async function buildReceipt(fields) {
  const body = {
    v: 1,
    type: "zero-retention-inference-receipt",
    receiptId: crypto.randomUUID(),
    requestId: fields.requestId,
    issuedAt: new Date().toISOString(),
    tenantId: fields.tenantId,
    model: fields.model,
    provider: fields.provider,
    stream: false,
    zeroRetention: true,
    plaintextPersisted: false,
    retentionPolicy: "plaintext-discarded-after-response; not logged; not persisted",
    promptSha256: fields.promptSha256,
    completionSha256: fields.completionSha256,
    requestCiphertextSha256: fields.requestCiphertextSha256,
    calledUpstream: fields.calledUpstream === true,
    inferenceMode: fields.inferenceMode || "stub",
    ...(fields.attempted ? { attempted: fields.attempted } : {}),
  };
  const signature = await signBytes(edPriv, new TextEncoder().encode(canonicalJson(body)));
  return { body, signature: bytesToB64(signature) };
}

const app = express();
app.disable("x-powered-by");
app.use((req, res, next) => {
  res.setHeader("Access-Control-Allow-Origin", process.env.CORS_ORIGIN || "*");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Request-Id, X-Tenant-Id");
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  if (req.method === "OPTIONS") {
    res.sendStatus(204);
    return;
  }
  next();
});
app.use(express.json({ limit: "4mb" }));

app.get("/health", (_req, res) => {
  res.json({
    ok: true,
    service: "tee-enclave-mock",
    provider: process.env.TEE_PROVIDER || "mock",
    stream: false,
    holdsPrivateKey: true,
    mockMode: process.env.MOCK_MODE ?? null,
    channel: resolveChannel().channel,
    inference: isChutesProvider() ? "chutes" : resolveInferenceMode().kind,
    publicKeyOnlyAt: "/v1/attestation",
  });
});

app.get("/v1/channel", (_req, res) => {
  const channel = resolveChannel();
  res.json({
    provider: channel.provider,
    channel: channel.channel,
    model: channel.channel === "chutes" ? channel.model : "",
    chuteId: "",
    keyConfigured: channel.channel === "chutes" ? chutesKeyConfigured() : false,
    stream: false,
  });
});

app.get("/v1/attestation", async (_req, res) => {
  if (isChutesProvider()) {
    res.status(409).json({
      error: "chutes_channel",
      message: "Chutes mode does not publish the demo enclave public key.",
    });
    return;
  }
  res.json(await buildAttestation());
});

app.get("/v1/adapter", (_req, res) => {
  res.json({
    active: isChutesProvider() ? resolveChannel() : resolveInferenceMode(),
    mockMode: process.env.MOCK_MODE ?? null,
    implemented: ["mock", "openai-compatible", "phala-redpill", "near-ai", "chutes"],
    note: "MOCK_MODE=true forces the demo stub and does not override TEE_PROVIDER=chutes. A failed Chutes attestation does not fall back to the demo public key. Other real adapters fall back to the stub when configuration is missing or the call fails, and the receipt sets calledUpstream=false.",
  });
});

app.post("/v1/chutes/verify", async (req, res) => {
  if (!isChutesProvider()) {
    res.status(409).json({ error: "chutes_disabled" });
    return;
  }
  try {
    const result = await verifyChutesChannel(req.body?.attestationNonce, req.body?.excludeInstanceIds);
    res.status(result.http).json(result.body);
  } catch (error) {
    const name = error instanceof Error ? error.name : "Error";
    console.error(`[TEE][CHUTES] verify failed name=${name}`);
    res.status(500).json({
      provider: "chutes",
      stream: false,
      verified: false,
      confidentialCompute: false,
      reason: "verify-failed",
      instances: [],
    });
  }
});

app.post("/v1/chutes/invoke", async (req, res) => {
  if (!isChutesProvider()) {
    res.status(409).json({ error: "chutes_disabled" });
    return;
  }
  try {
    const result = await invokeChutesCiphertext(req.body || {});
    res.status(result.http).json(result.body);
  } catch (error) {
    const name = error instanceof Error ? error.name : "Error";
    console.error(`[TEE][CHUTES] invoke failed name=${name}`);
    res.status(500).json({ error: "invoke-failed" });
  }
});

app.post("/v1/inference", async (req, res) => {
  if (isChutesProvider()) {
    console.error("[TEE][CHUTES] Refusing /v1/inference. This process does not decrypt the user request.");
    res.status(409).json({ error: "chutes_channel", message: "Chutes mode does not decrypt the user request in this process." });
    return;
  }
  const body = req.body || {};
  if (body.stream !== false) {
    res.status(400).json({ error: "stream_must_be_false", message: "v1 accepts a whole payload only. stream must be false." });
    return;
  }
  if (typeof body.messages !== "string" || typeof body.ephemeralPublicKey !== "string" || typeof body.nonce !== "string") {
    res.status(400).json({ error: "ciphertext_required" });
    return;
  }

  const ephemeralRaw = b64ToBytes(body.ephemeralPublicKey);
  let inner;
  try {
    // Only the enclave private key can open messages sealed to the enclave public key.
    inner = await openSeal({
      myPrivateKey: xPriv,
      theirPublicRaw: ephemeralRaw,
      nonceB64: body.nonce,
      ciphertextB64: body.messages,
      aadBytes: ephemeralRaw,
      infoLabel: REQUEST_INFO,
    });
  } catch {
    console.error("[TEE] Ciphertext decryption failed. The ciphertext and the attempt were not logged.");
    res.status(400).json({ error: "decrypt_failed" });
    return;
  }

  if (!inner || !Array.isArray(inner.messages) || inner.messages.length === 0) {
    res.status(400).json({ error: "bad_payload" });
    return;
  }

  const plainChars = inner.messages.reduce((sum, message) => {
    const content = typeof message.content === "string" ? message.content : "";
    return sum + content.length;
  }, 0);
  // Zero retention: this line records length only. No question and no passage.
  console.log(`[TEE][DECRYPTED-INSIDE-ENCLAVE] Decrypted inside the enclave. Plaintext stays in process memory. Log records length only chars=${plainChars}`);

  let completion;
  try {
    completion = await complete({
      messages: inner.messages,
      model: inner.model || body.model,
    });
  } catch (error) {
    console.error(`[TEE][ADAPTER] Inference failed. Falling back to the demo stub code=${error.code || "inference_failed"}`);
    completion = {
      content: "The encrypted channel received the request. There is nothing to quote.",
      model: "local-stub",
      provider: "local-stub",
      stub: true,
      calledUpstream: false,
      inferenceMode: "stub",
      attempted: "inference-failed",
    };
  }

  const responsePayload = {
    content: completion.content,
    model: completion.model,
    provider: completion.provider,
    stub: completion.stub,
    calledUpstream: completion.calledUpstream === true,
    inferenceMode: completion.inferenceMode || "stub",
  };
  // Seal the answer to the browser ephemeral public key. The router cannot open it because the ephemeral private key stays in the browser.
  const sealed = await seal({
    myPrivateKey: xPriv,
    theirPublicRaw: ephemeralRaw,
    payload: responsePayload,
    aadBytes: ephemeralRaw,
    infoLabel: RESPONSE_INFO,
  });

  const promptSha256 = await sha256Hex(payloadBytes(inner));
  const completionSha256 = await sha256Hex(new TextEncoder().encode(completion.content));
  const requestCiphertextSha256 = await sha256Hex(new TextEncoder().encode(body.messages));
  const receipt = await buildReceipt({
    requestId: req.get("x-request-id") || crypto.randomUUID(),
    tenantId: req.get("x-tenant-id") || "unknown",
    model: completion.model,
    provider: completion.provider,
    promptSha256,
    completionSha256,
    requestCiphertextSha256,
    calledUpstream: completion.calledUpstream === true,
    inferenceMode: completion.inferenceMode || "stub",
    attempted: completion.attempted || "",
  });

  console.log(
    `[TEE][ZERO-RETENTION] Answer re-encrypted and receipt ${receipt.body.receiptId} signed. The plaintext answer is not written to disk or to the log.`,
  );

  res.json({
    id: `chatcmpl-${receipt.body.receiptId}`,
    object: "chat.completion",
    stream: false,
    encrypted: true,
    nonce: sealed.nonce,
    ciphertext: sealed.ciphertext,
    model: completion.model,
    provider: completion.provider,
    receipt,
  });
});

app.listen(PORT, "0.0.0.0", () => {
  console.log(`[TEE] Confidential inference node listening on 0.0.0.0:${PORT}`);
});
