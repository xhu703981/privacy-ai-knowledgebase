/**
 * 盲路由 / blind courier
 *
 * 硬红线：这个进程不持有飞地私钥，也不持有模型 API Key。
 * 它做三件事：
 *   1. 认出是哪家企业客户（API Key → 租户）；
 *   2. 记下请求次数和密文字节，供计费；
 *   3. 把密文原样交给上游飞地，再把飞地的响应原样交回。
 *
 * messages 在这里必须是 Base64 字符串。它是 AES-GCM 密文，不是聊天记录。
 * 下面的演示日志会把这段密文的头部打出来。能读成中文问题，就说明实现错了。
 */
import express from "express";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { anchorCiphertextForward, anchorModeLabel, anchorReceipt, getAnchor } from "./anchor.js";

const forbiddenNames = [
  "TEE_KEY_SEED",
  "TEE_PRIVATE_KEY",
  "LLM_API_KEY",
  "PHALA_API_KEY",
  "NEAR_AI_API_KEY",
  "CHUTES_API_KEY",
  "CHUTES_KEY",
  "CHUTES_API_TOKEN",
  "CHUTES_KEY_DIR",
];
const forbiddenPresent = forbiddenNames.filter((name) => String(process.env[name] || "").trim());
const leakedKey = Object.entries(process.env).find(([, value]) => typeof value === "string" && value.includes("cpk_"));
if (forbiddenPresent.length > 0 || leakedKey) {
  console.error(
    "[BLIND-ROUTER][REFUSE] 环境里出现了飞地私钥、模型密钥或 Chutes 密钥。盲路由拒绝持有这些材料，进程退出。",
  );
  process.exit(1);
}

const PORT = Number(process.env.PORT || 8640);
const TEE_UPSTREAM = process.env.TEE_UPSTREAM || "http://127.0.0.1:8641";
const USAGE_FILE = process.env.USAGE_FILE || path.join(process.cwd(), "data", "usage.json");
const DEMO_API_KEY = process.env.DEMO_API_KEY || "sk-demo-blind-router";
const TENANT = {
  id: process.env.TENANT_ID || "demo-enterprise",
  name: process.env.TENANT_NAME || "Acme",
  apiKey: DEMO_API_KEY,
  plan: process.env.TENANT_PLAN || "pilot",
};

console.log("[BLIND-ROUTER] Startup check passed: this process has no enclave private key and no model API key.");
console.log(`[BLIND-ROUTER] 上游飞地 ${TEE_UPSTREAM} 。本服务不会改密文，也没有解密步骤。`);
console.log(
  `[BLIND-ROUTER] 锚定模式 ${anchorModeLabel()}。账本只记录回执摘要。未配置链上私钥时交易哈希是本地模拟，不是广播上链。`,
);

function hashesEqual(left, right) {
  const a = crypto.createHash("sha256").update(String(left)).digest();
  const b = crypto.createHash("sha256").update(String(right)).digest();
  return crypto.timingSafeEqual(a, b);
}

function readBearer(req) {
  const header = req.get("authorization") || "";
  const match = header.match(/^Bearer\s+(\S+)\s*$/i);
  return match ? match[1] : "";
}

function loadUsage() {
  try {
    return JSON.parse(fs.readFileSync(USAGE_FILE, "utf8"));
  } catch {
    return { tenants: {} };
  }
}

function saveUsage(store) {
  fs.mkdirSync(path.dirname(USAGE_FILE), { recursive: true });
  fs.writeFileSync(USAGE_FILE, JSON.stringify(store, null, 2));
}

function tenantUsage() {
  const store = loadUsage();
  return (
    store.tenants[TENANT.id] || {
      requests: 0,
      ciphertextBytesIn: 0,
      ciphertextBytesOut: 0,
      lastRequestAt: null,
    }
  );
}

function recordForward(bytesIn, bytesOut) {
  const store = loadUsage();
  const current = store.tenants[TENANT.id] || {
    requests: 0,
    ciphertextBytesIn: 0,
    ciphertextBytesOut: 0,
    lastRequestAt: null,
  };
  current.requests += 1;
  current.ciphertextBytesIn += bytesIn;
  current.ciphertextBytesOut += bytesOut;
  current.lastRequestAt = new Date().toISOString();
  store.tenants[TENANT.id] = current;
  saveUsage(store);
  return current;
}

const app = express();
app.disable("x-powered-by");
app.use((req, res, next) => {
  res.setHeader("Access-Control-Allow-Origin", process.env.CORS_ORIGIN || "*");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Request-Id");
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  res.setHeader(
    "Access-Control-Expose-Headers",
    "X-Blind-Router, X-Usage-Requests, X-Anchor-Tx, X-Anchor-Mode, X-Anchor-Receipt-Sha256, X-Anchor-Status",
  );
  if (req.method === "OPTIONS") {
    res.sendStatus(204);
    return;
  }
  next();
});

// 保留原始字节，转发给飞地时连空格和键序都不改。
app.use(
  express.json({
    limit: "4mb",
    verify: (req, _res, buffer) => {
      req.rawBody = Buffer.from(buffer);
    },
  }),
);

function requireTenant(req, res) {
  const presented = readBearer(req);
  if (!presented || !hashesEqual(presented, TENANT.apiKey)) {
    console.log("[BLIND-ROUTER] 拒绝了一次租户校验失败的请求。不记录密钥，也不记录 body。");
    res.status(401).json({ error: "unauthorized", message: "企业 API Key 无效" });
    return null;
  }
  return TENANT;
}

app.get("/health", (_req, res) => {
  res.json({
    ok: true,
    service: "blind-router",
    holdsPrivateKey: false,
    stream: false,
    upstream: TEE_UPSTREAM,
    plaintextLogged: false,
    anchor: anchorModeLabel(),
  });
});

app.get("/v1/tenants/me", (req, res) => {
  const tenant = requireTenant(req, res);
  if (!tenant) return;
  res.json({
    id: tenant.id,
    name: tenant.name,
    plan: tenant.plan,
  });
});

app.get("/v1/usage", (req, res) => {
  const tenant = requireTenant(req, res);
  if (!tenant) return;
  const usage = tenantUsage();
  res.json({
    tenantId: tenant.id,
    name: tenant.name,
    plan: tenant.plan,
    ...usage,
    plaintextLogged: false,
  });
});

app.get("/v1/anchors/:receiptId", (req, res) => {
  const tenant = requireTenant(req, res);
  if (!tenant) return;
  if (!/^[A-Za-z0-9-]{8,80}$/.test(req.params.receiptId)) {
    res.status(400).json({ error: "bad_id" });
    return;
  }
  const record = getAnchor(req.params.receiptId);
  if (!record) {
    res.status(404).json({ error: "not_found" });
    return;
  }
  res.json(record);
});

function idOk(value) {
  return typeof value === "string" && /^[0-9a-fA-F-]{8,80}$/.test(value);
}

async function forwardChutes(req, res, tenant, body) {
  const allowed = new Set(["stream", "provider", "chuteId", "instanceId", "ciphertext", "e2ePath"]);
  const unexpected = Object.keys(body).filter((key) => !allowed.has(key));
  if (unexpected.length > 0 || body.stream !== false || body.provider !== "chutes" || body.e2ePath !== "/v1/chat/completions") {
    res.status(400).json({ error: "unexpected_field", message: "Chutes 报文只接受已加密字段" });
    return;
  }
  if (!idOk(body.chuteId) || !idOk(body.instanceId)) {
    res.status(400).json({ error: "bad_instance" });
    return;
  }
  const ciphertext = typeof body.ciphertext === "string" ? body.ciphertext.replace(/\s/g, "") : "";
  if (!/^[A-Za-z0-9+/=]+$/.test(ciphertext) || ciphertext.length < 1488) {
    res.status(400).json({ error: "ciphertext_required" });
    return;
  }
  const serialized = JSON.stringify(body);
  if (/[\u4e00-\u9fff]/.test(serialized) || /"role"\s*:/.test(serialized) || /"content"\s*:/.test(serialized) || /"messages"\s*:/.test(serialized)) {
    console.error("[BLIND-ROUTER][REJECT] Chutes body contains plaintext or a message field. Not forwarded.");
    res.status(400).json({ error: "plaintext_rejected" });
    return;
  }

  const requestId = req.get("x-request-id") || crypto.randomUUID();
  const ciphertextSha = crypto.createHash("sha256").update(ciphertext).digest("hex");
  const head = ciphertext.slice(0, 48);
  console.log("======== BLIND ROUTER ========");
  console.log("[BLIND-ROUTER][CIPHERTEXT-ONLY] This is a Chutes E2EE ciphertext. This process has no private key and will not decrypt it.");
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant=${tenant.id} requestId=${requestId} provider=chutes instance=${body.instanceId} bytes=${ciphertext.length} sha256=${ciphertextSha} head=${head}…`,
  );
  console.log("[BLIND-ROUTER][CIPHERTEXT-ONLY] If the head above can be read as a question or a document, this demo has failed.");
  console.log("==============================================");

  let upstream;
  try {
    upstream = await fetch(new URL("/v1/chutes/invoke", TEE_UPSTREAM), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Tenant-Id": tenant.id,
        "X-Request-Id": requestId,
      },
      body: req.rawBody,
    });
  } catch (error) {
    console.error(`[BLIND-ROUTER] 上游飞地不可达：${error.message}`);
    res.status(502).json({ error: "upstream_unreachable" });
    return;
  }

  const responseBytes = Buffer.from(await upstream.arrayBuffer());
  const usage = recordForward(ciphertext.length, responseBytes.length);
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] 已原样回传 Chutes 响应 bytes=${responseBytes.length} 累计请求=${usage.requests}。响应体未解密。`,
  );

  let anchor = null;
  if (upstream.ok) {
    try {
      const parsed = JSON.parse(responseBytes.toString("utf8"));
      if (
        parsed?.provider === "chutes" &&
        parsed.instanceId === body.instanceId &&
        parsed.chuteId === body.chuteId &&
        typeof parsed.ciphertext === "string" &&
        typeof parsed.forwardId === "string" &&
        /^[A-Za-z0-9-]{8,80}$/.test(parsed.forwardId)
      ) {
        anchor = await anchorCiphertextForward({
          forwardId: parsed.forwardId,
          requestCiphertext: ciphertext,
          responseCiphertext: parsed.ciphertext,
          instanceId: parsed.instanceId,
          chuteId: parsed.chuteId,
        });
      }
    } catch {
      console.error("[BLIND-ROUTER][ANCHOR] 锚定跳过。未记录响应正文。");
    }
  }

  res.status(upstream.status);
  res.setHeader("Content-Type", upstream.headers.get("content-type") || "application/json");
  res.setHeader("X-Blind-Router", "ciphertext-passthrough");
  res.setHeader("X-Usage-Requests", String(usage.requests));
  if (anchor) {
    res.setHeader("X-Anchor-Tx", anchor.txHash);
    res.setHeader("X-Anchor-Mode", anchor.mode);
    res.setHeader("X-Anchor-Receipt-Sha256", anchor.receiptSha256);
    res.setHeader("X-Anchor-Status", "anchored");
  }
  res.send(responseBytes);
}

app.post("/v1/chat/completions", async (req, res) => {
  const tenant = requireTenant(req, res);
  if (!tenant) return;

  const body = req.body || {};
  if (body.provider === "chutes") {
    await forwardChutes(req, res, tenant, body);
    return;
  }
  // v1 没有流。缺省也不放行，避免客户端悄悄改回 OpenAI 的默认流式。
  if (body.stream !== false) {
    res.status(400).json({
      error: "stream_must_be_false",
      message: "v1 只接受 stream:false 的整包密文请求",
    });
    return;
  }
  const allowedFields = new Set(["stream", "model", "ephemeralPublicKey", "nonce", "messages"]);
  const unexpected = Object.keys(body).filter((key) => !allowedFields.has(key));
  if (unexpected.length > 0) {
    console.error(`[BLIND-ROUTER][REJECT] 出现协议外字段 ${unexpected.join(",")}，拒绝转发，避免正文混进明文栏。`);
    res.status(400).json({
      error: "unexpected_field",
      message: "只接受 stream、model、ephemeralPublicKey、nonce、messages",
    });
    return;
  }
  if (body.model != null && (typeof body.model !== "string" || body.model.length > 80 || /[\u4e00-\u9fff]/.test(body.model))) {
    res.status(400).json({
      error: "bad_model",
      message: "model 只作为计费标签，不能携带问题或文档",
    });
    return;
  }
  if (Array.isArray(body.messages)) {
    console.error("[BLIND-ROUTER][REJECT] messages 是数组。这是明文聊天结构，拒绝转发。");
    res.status(400).json({
      error: "plaintext_rejected",
      message: "messages 必须是密文字符串，不能是明文消息数组",
    });
    return;
  }
  if (typeof body.messages !== "string" || !/^[A-Za-z0-9+/=\s]+$/.test(body.messages) || body.messages.length < 32) {
    res.status(400).json({
      error: "ciphertext_required",
      message: "messages 必须是 Base64 密文",
    });
    return;
  }
  if (typeof body.ephemeralPublicKey !== "string" || typeof body.nonce !== "string") {
    res.status(400).json({ error: "missing_ephemeral_key", message: "缺少临时公钥或 nonce" });
    return;
  }
  const serialized = JSON.stringify(body);
  if (/"role"\s*:/.test(serialized) || /"content"\s*:/.test(serialized)) {
    console.error("[BLIND-ROUTER][REJECT] Request JSON contains role/content. Treated as plaintext and not forwarded.");
    res.status(400).json({ error: "plaintext_rejected", message: "The request body contains a plaintext message field." });
    return;
  }

  const requestId = req.get("x-request-id") || crypto.randomUUID();
  const ciphertextSha = crypto.createHash("sha256").update(body.messages).digest("hex");
  const head = body.messages.slice(0, 48);

  // ===== 演示日志：给客户在终端里直接看。这里只有密文。 =====
  console.log("======== BLIND ROUTER ========");
  console.log("[BLIND-ROUTER][CIPHERTEXT-ONLY] messages is Base64 ciphertext. This process has no private key and will not decrypt it.");
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant=${tenant.id} requestId=${requestId} model=${body.model || "-"} bytes=${body.messages.length} sha256=${ciphertextSha} head=${head}…`,
  );
  console.log("[BLIND-ROUTER][CIPHERTEXT-ONLY] If the head above can be read as a question or a document, this demo has failed.");
  console.log("==============================================");

  let upstream;
  try {
    upstream = await fetch(new URL("/v1/inference", TEE_UPSTREAM), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Tenant-Id": tenant.id,
        "X-Request-Id": requestId,
      },
      // rawBody 是客户端原始字节，不是重新序列化的对象。
      body: req.rawBody,
    });
  } catch (error) {
    console.error(`[BLIND-ROUTER] 上游飞地不可达：${error.message}`);
    res.status(502).json({ error: "upstream_unreachable" });
    return;
  }

  const responseBytes = Buffer.from(await upstream.arrayBuffer());
  const usage = recordForward(body.messages.length, responseBytes.length);
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] 已原样回传飞地响应 bytes=${responseBytes.length} 累计请求=${usage.requests}。响应体未解密。`,
  );

  let anchor = null;
  if (upstream.ok) {
    try {
      const parsed = JSON.parse(responseBytes.toString("utf8"));
      if (parsed?.receipt?.body && parsed?.receipt?.signature) {
        anchor = await anchorReceipt(parsed.receipt);
      }
    } catch {
      console.error("[BLIND-ROUTER][ANCHOR] 锚定跳过。未记录响应正文。");
    }
  }

  res.status(upstream.status);
  res.setHeader("Content-Type", upstream.headers.get("content-type") || "application/json");
  res.setHeader("X-Blind-Router", "ciphertext-passthrough");
  res.setHeader("X-Usage-Requests", String(usage.requests));
  if (anchor) {
    res.setHeader("X-Anchor-Tx", anchor.txHash);
    res.setHeader("X-Anchor-Mode", anchor.mode);
    res.setHeader("X-Anchor-Receipt-Sha256", anchor.receiptSha256);
    res.setHeader("X-Anchor-Status", "anchored");
  }
  res.send(responseBytes);
});

app.listen(PORT, "0.0.0.0", () => {
  console.log(`[BLIND-ROUTER] 监听 0.0.0.0:${PORT} 租户=${TENANT.id} 用量文件=${USAGE_FILE}`);
});
