/**
 * Blind router.
 *
 * This process holds no enclave private key and no model API key.
 * It does three things:
 *   1. Map the API key to a tenant.
 *   2. Count requests and ciphertext bytes for billing.
 *   3. Forward ciphertext to the upstream enclave and return the response unchanged.
 *
 * messages must be a Base64 string. It is AES-GCM ciphertext, not a chat transcript.
 * The demo log prints the head of that ciphertext. If the head reads as a question, the build is wrong.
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
    "[BLIND-ROUTER][REFUSE] The environment contains an enclave private key, a model key, or a Chutes key. The blind router will not hold that material. Exiting.",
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
console.log(`[BLIND-ROUTER] Upstream enclave ${TEE_UPSTREAM}. This service does not modify ciphertext and has no decrypt step.`);
console.log(
  `[BLIND-ROUTER] Anchor mode ${anchorModeLabel()}. The ledger stores receipt digests only. Without a chain key the transaction hash is simulated and is not broadcast.`,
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

// Keep the raw bytes. Forwarding must not change whitespace or key order.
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
    console.log("[BLIND-ROUTER] Rejected a request that failed tenant authentication. The key and the body were not logged.");
    res.status(401).json({ error: "unauthorized", message: "The enterprise API key is not valid." });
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
    res.status(400).json({ error: "unexpected_field", message: "A Chutes request accepts encrypted fields only." });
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
      signal: AbortSignal.timeout(180000),
    });
  } catch (error) {
    console.error(`[BLIND-ROUTER] Upstream enclave is unreachable: ${error.message}`);
    res.status(502).json({ error: "upstream_unreachable" });
    return;
  }

  const responseBytes = Buffer.from(await upstream.arrayBuffer());
  const usage = recordForward(ciphertext.length, responseBytes.length);
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] Returned the Chutes response unchanged bytes=${responseBytes.length} requests=${usage.requests}. The body was not decrypted.`,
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
      console.error("[BLIND-ROUTER][ANCHOR] Anchor skipped. The response body was not logged.");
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
  // v1 has no streaming. A missing stream flag is also rejected so a client cannot fall back to streamed OpenAI defaults.
  if (body.stream !== false) {
    res.status(400).json({
      error: "stream_must_be_false",
      message: "v1 accepts only a whole-payload ciphertext request with stream:false",
    });
    return;
  }
  const allowedFields = new Set(["stream", "model", "ephemeralPublicKey", "nonce", "messages"]);
  const unexpected = Object.keys(body).filter((key) => !allowedFields.has(key));
  if (unexpected.length > 0) {
    console.error(`[BLIND-ROUTER][REJECT] Unexpected fields ${unexpected.join(",")}. Not forwarded, so plaintext cannot ride in an extra field.`);
    res.status(400).json({
      error: "unexpected_field",
      message: "Accepted fields are stream, model, ephemeralPublicKey, nonce, and messages.",
    });
    return;
  }
  if (body.model != null && (typeof body.model !== "string" || body.model.length > 80 || /[\u4e00-\u9fff]/.test(body.model))) {
    res.status(400).json({
      error: "bad_model",
      message: "model is a billing label and cannot carry a question or a document.",
    });
    return;
  }
  if (Array.isArray(body.messages)) {
    console.error("[BLIND-ROUTER][REJECT] messages is an array. That is a plaintext chat structure. Not forwarded.");
    res.status(400).json({
      error: "plaintext_rejected",
      message: "messages must be a ciphertext string, not a plaintext message array.",
    });
    return;
  }
  if (typeof body.messages !== "string" || !/^[A-Za-z0-9+/=\s]+$/.test(body.messages) || body.messages.length < 32) {
    res.status(400).json({
      error: "ciphertext_required",
      message: "messages must be Base64 ciphertext.",
    });
    return;
  }
  if (typeof body.ephemeralPublicKey !== "string" || typeof body.nonce !== "string") {
    res.status(400).json({ error: "missing_ephemeral_key", message: "The ephemeral public key or nonce is missing." });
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

  // Demo log for the terminal. Ciphertext only.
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
      // rawBody is the client bytes, not a re-serialized object.
      body: req.rawBody,
      signal: AbortSignal.timeout(180000),
    });
  } catch (error) {
    console.error(`[BLIND-ROUTER] Upstream enclave is unreachable: ${error.message}`);
    res.status(502).json({ error: "upstream_unreachable" });
    return;
  }

  const responseBytes = Buffer.from(await upstream.arrayBuffer());
  const usage = recordForward(body.messages.length, responseBytes.length);
  console.log(
    `[BLIND-ROUTER][CIPHERTEXT-ONLY] Returned the enclave response unchanged bytes=${responseBytes.length} requests=${usage.requests}. The body was not decrypted.`,
  );

  let anchor = null;
  if (upstream.ok) {
    try {
      const parsed = JSON.parse(responseBytes.toString("utf8"));
      if (parsed?.receipt?.body && parsed?.receipt?.signature) {
        anchor = await anchorReceipt(parsed.receipt);
      }
    } catch {
      console.error("[BLIND-ROUTER][ANCHOR] Anchor skipped. The response body was not logged.");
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
  console.log(`[BLIND-ROUTER] Listening on 0.0.0.0:${PORT} tenant=${TENANT.id} usage=${USAGE_FILE}`);
});
