/**
 * tee-enclave-mock
 *
 * 这个进程扮演“上游机密推理节点”。演示里它是普通 Node 进程；
 * 结构按真实 TEE 来摆：私钥只在这里出现，证明从这里签发，密文在这里解开。
 *
 * 盲路由没有这些密钥。客户走读时可以对比 blind-router/src/index.js：
 * 那边禁止 TEE_KEY_SEED，也没有 import 本文件。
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
      "[TEE][PIN-MISMATCH] 当前 TEE_KEY_SEED 派生的公钥与 trust/pinned-public.json 不一致。浏览器会失败关闭。请运行 node scripts/derive-trust.mjs 后重新构建前端。",
    );
  } else {
    console.log("[TEE] 公钥与仓库内钉扎信任根一致。");
  }
}

// 启动自检：临时密钥加密一个探测包，再用飞地私钥解开。日志不写探测明文。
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
  console.error("[TEE] 启动自检失败：混合加密往返没有还原探测包。");
  process.exit(1);
}
console.log("[TEE] 启动自检通过：X25519 + HKDF-SHA256 + AES-256-GCM 往返成功。探测明文未写入日志。");
const bootChannel = resolveChannel();
if (bootChannel.channel === "chutes") {
  console.log("[TEE][CHUTES] 当前是 Chutes 通道。演示飞地公钥不用于加密，/v1/inference 拒绝解密。");
  console.log(`[TEE][CHUTES] model=${bootChannel.model} keyConfigured=${chutesKeyConfigured()} 密钥内容不写日志`);
} else {
  console.log(`[TEE] 加密公钥 ${keys.encryptionPublicKey}`);
  console.log(`[TEE] 硬件指纹 ${keys.hardwareFingerprint}`);
}
const bootMode = resolveInferenceMode();
console.log(
  `[TEE] MOCK_MODE=${process.env.MOCK_MODE ?? "(unset)"} channel=${bootChannel.channel} 推理=${bootChannel.channel === "chutes" ? "chutes" : bootMode.kind} provider=${bootChannel.provider}`,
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
    // 加密通道继续用钉扎的 mock-v1。远程证明只是附加状态，失败不影响绿盾。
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
      message: "Chutes 模式不提供演示飞地公钥",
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
    note: "MOCK_MODE=true 强制演示存根，但不覆盖 TEE_PROVIDER=chutes。Chutes 证明失败不会退回演示公钥。其他真实适配器缺配置或调用失败时回退存根，并在回执里标明 calledUpstream=false。",
  });
});

app.post("/v1/chutes/verify", async (req, res) => {
  if (!isChutesProvider()) {
    res.status(409).json({ error: "chutes_disabled" });
    return;
  }
  const result = await verifyChutesChannel(req.body?.attestationNonce);
  res.status(result.http).json(result.body);
});

app.post("/v1/chutes/invoke", async (req, res) => {
  if (!isChutesProvider()) {
    res.status(409).json({ error: "chutes_disabled" });
    return;
  }
  const result = await invokeChutesCiphertext(req.body || {});
  res.status(result.http).json(result.body);
});

app.post("/v1/inference", async (req, res) => {
  if (isChutesProvider()) {
    console.error("[TEE][CHUTES] 拒绝 /v1/inference。本进程不解密用户请求。");
    res.status(409).json({ error: "chutes_channel", message: "Chutes 模式不在本进程解密用户请求" });
    return;
  }
  const body = req.body || {};
  if (body.stream !== false) {
    res.status(400).json({ error: "stream_must_be_false", message: "v1 只接受整包请求，stream 必须为 false" });
    return;
  }
  if (typeof body.messages !== "string" || typeof body.ephemeralPublicKey !== "string" || typeof body.nonce !== "string") {
    res.status(400).json({ error: "ciphertext_required" });
    return;
  }

  const ephemeralRaw = b64ToBytes(body.ephemeralPublicKey);
  let inner;
  try {
    // 只有飞地私钥能解开浏览器用飞地公钥加密的 messages。
    inner = await openSeal({
      myPrivateKey: xPriv,
      theirPublicRaw: ephemeralRaw,
      nonceB64: body.nonce,
      ciphertextB64: body.messages,
      aadBytes: ephemeralRaw,
      infoLabel: REQUEST_INFO,
    });
  } catch {
    console.error("[TEE] 密文解密失败。不记录密文，也不记录尝试内容。");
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
  // 零留存：这一行故意只有长度，没有问题、没有文档片段。
  console.log(`[TEE][DECRYPTED-INSIDE-ENCLAVE] 解密成功。明文留在进程内存，日志只记长度 chars=${plainChars}`);

  let completion;
  try {
    completion = await complete({
      messages: inner.messages,
      model: inner.model || body.model,
    });
  } catch (error) {
    console.error(`[TEE][ADAPTER] 推理异常，回退演示存根 code=${error.code || "inference_failed"}`);
    completion = {
      content: "已在加密通道内收到请求。当前没有可引用的内容。",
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
  // 用浏览器临时公钥把回答封上。路由拿回去也解不开，因为临时私钥在浏览器里。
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
    `[TEE][ZERO-RETENTION] 回答已重新加密并签发回执 ${receipt.body.receiptId}。明文回答不落盘、不写日志。`,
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
  console.log(`[TEE] 机密推理节点监听 0.0.0.0:${PORT}`);
});
