/**
 * Reads the Chutes catalog, instances, and evidence.
 * Logs record status codes only. They do not record Authorization or user plaintext.
 */
import { loadChutesKey } from "./key.js";

const API_BASE = () => (process.env.CHUTES_API_BASE || "https://api.chutes.ai").replace(/\/$/, "");
const MODELS_BASE = () => (process.env.CHUTES_MODELS_BASE || "https://llm.chutes.ai").replace(/\/$/, "");

export function configuredModel() {
  return (process.env.CHUTES_MODEL || "google/gemma-4-31B-turbo-TEE").trim();
}

async function readJson(response) {
  const text = await response.text();
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

export async function fetchCatalog(modelName) {
  let response;
  try {
    response = await fetch(`${MODELS_BASE()}/v1/models`, {
      headers: { Accept: "application/json" },
      signal: AbortSignal.timeout(20000),
    });
  } catch {
    return { ok: false, reason: "catalog-unavailable" };
  }
  if (!response.ok) return { ok: false, reason: "catalog-unavailable", status: response.status };
  const body = await readJson(response);
  const rows = Array.isArray(body?.data) ? body.data : [];
  const model = rows.find((row) => row && row.id === modelName);
  if (!model) return { ok: false, reason: "model-not-in-catalog" };
  return {
    ok: true,
    model: model.id,
    chuteId: typeof model.chute_id === "string" ? model.chute_id : "",
    confidentialCompute: model.confidential_compute === true,
  };
}

export async function fetchInstances(chuteId, key) {
  let response;
  try {
    response = await fetch(`${API_BASE()}/e2e/instances/${encodeURIComponent(chuteId)}`, {
      headers: { Authorization: `Bearer ${key}`, Accept: "application/json" },
      signal: AbortSignal.timeout(30000),
    });
  } catch {
    return { ok: false, reason: "discovery-unavailable" };
  }
  if (!response.ok) return { ok: false, reason: "discovery-unavailable", status: response.status };
  const body = await readJson(response);
  const instances = Array.isArray(body?.instances) ? body.instances : [];
  // Chutes documents nonce_expires_in as 60s (about 75s in Redis) and returns at most five instances.
  const expiresAtSec = Number(body?.nonce_expires_at);
  const expiresInSec = Number(body?.nonce_expires_in);
  const expiresAtMs =
    Number.isFinite(expiresAtSec) && expiresAtSec > 0
      ? expiresAtSec * 1000
      : Date.now() + (Number.isFinite(expiresInSec) && expiresInSec > 0 ? expiresInSec : 60) * 1000;
  return {
    ok: true,
    expiresAtMs,
    instances: instances
      .filter((item) => item && typeof item.instance_id === "string" && typeof item.e2e_pubkey === "string")
      .map((item) => ({
        instanceId: item.instance_id,
        e2ePubkeyB64: item.e2e_pubkey,
        nonces: Array.isArray(item.nonces) ? item.nonces.filter((nonce) => typeof nonce === "string") : [],
      })),
  };
}

export async function fetchEvidence(chuteId, attestationNonce, key) {
  const url = new URL(`${API_BASE()}/chutes/${encodeURIComponent(chuteId)}/evidence`);
  url.searchParams.set("nonce", attestationNonce);
  let response;
  try {
    response = await fetch(url, {
      headers: { Authorization: `Bearer ${key}`, Accept: "application/json" },
      signal: AbortSignal.timeout(90000),
    });
  } catch {
    return { ok: false, reason: "evidence-unavailable" };
  }
  if (!response.ok) return { ok: false, reason: "evidence-unavailable", status: response.status };
  const body = await readJson(response);
  return {
    ok: true,
    evidence: Array.isArray(body?.evidence) ? body.evidence : [],
    failedInstanceIds: Array.isArray(body?.failed_instance_ids) ? body.failed_instance_ids.map(String) : [],
  };
}

export async function forwardInvoke({ chuteId, instanceId, nonce, ciphertext }) {
  const key = loadChutesKey();
  if (!key) return { ok: false, status: 503, reason: "key-missing" };
  let response;
  try {
    response = await fetch(`${API_BASE()}/e2e/invoke`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${key}`,
        "X-Chute-Id": chuteId,
        "X-Instance-Id": instanceId,
        "X-E2E-Nonce": nonce,
        "X-E2E-Stream": "false",
        "X-E2E-Path": "/v1/chat/completions",
        "Content-Type": "application/octet-stream",
      },
      body: ciphertext,
      signal: AbortSignal.timeout(120000),
    });
  } catch {
    return { ok: false, status: 502, reason: "invoke-unreachable" };
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  if (!response.ok) {
    console.error(`[TEE][CHUTES] invoke HTTP ${response.status} bytes=${bytes.length} response body not logged`);
    return { ok: false, status: response.status, reason: "chutes_invoke_failed" };
  }
  if (bytes.length === 0 || bytes.length > 2_000_000) {
    return { ok: false, status: 502, reason: "chutes_invoke_failed" };
  }
  return { ok: true, status: 200, ciphertext: bytes };
}
