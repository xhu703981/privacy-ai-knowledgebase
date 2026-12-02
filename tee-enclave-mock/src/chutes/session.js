/**
 * Chutes channel: check the catalog and the evidence, then forward ciphertext that is already encrypted.
 * This process does not mint an encryption public key and does not decrypt the user question.
 */
import crypto from "node:crypto";
import os from "node:os";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { b64ToBytes } from "../../../shared/protocol.js";
import { decideInstance, expectedReportData } from "../../../shared/chutes-bind.js";
import {
  configuredModel,
  fetchCatalog,
  fetchEvidence,
  fetchInstances,
  forwardInvoke,
} from "./client.js";
import { loadChutesKey } from "./key.js";

const verifierPath = fileURLToPath(new URL("./verify_evidence.py", import.meta.url));

// Invocation nonces are not attestation nonces. Chutes returns at most five instances per
// GET /e2e/instances, each with single-use nonces (token_urlsafe). The client expiry is 60s.
// Reuse or the wrong instance is rejected. This map is the only place a nonce is kept, and
// only after this process has verified that instance. The browser never receives the nonce.
const BIND_TTL_MS = 30_000;
const bindings = new Map();

export function usableInvocationNonce(value) {
  return typeof value === "string" && /^[A-Za-z0-9_-]{8,200}$/.test(value);
}

function bindingKey(chuteId, instanceId) {
  return `${chuteId}\n${instanceId}`;
}

export function bindVerifiedInvocation({ chuteId, instanceId, nonce, expiresAtMs }, now = Date.now()) {
  if (!usableInvocationNonce(nonce)) return false;
  if (typeof instanceId !== "string" || !/^[0-9a-fA-F-]{36}$/.test(instanceId)) return false;
  const key = bindingKey(String(chuteId || ""), instanceId);
  const cap = Number(expiresAtMs);
  const expiresAt = Math.min(now + BIND_TTL_MS, Number.isFinite(cap) ? cap : now + BIND_TTL_MS);
  const current = bindings.get(key);
  if (expiresAt - now < 5000) return Boolean(current && current.expiresAt - now >= 5000);
  if (current && current.expiresAt > expiresAt) return true;
  bindings.set(key, { nonce, expiresAt });
  return true;
}

export function claimVerifiedInvocation(chuteId, instanceId, now = Date.now()) {
  const key = bindingKey(String(chuteId || ""), String(instanceId || ""));
  const row = bindings.get(key);
  if (!row) return { ok: false, reason: "missing" };
  bindings.delete(key);
  if (row.expiresAt <= now) return { ok: false, reason: "expired" };
  return { ok: true, nonce: row.nonce };
}

function notRun(reason) {
  return {
    dcapRan: false,
    dcapStatus: "not-run",
    debugDisabled: null,
    mrtd: "",
    reportDataFromQuote: "",
    bindingMatch: false,
    gpuRan: false,
    gpuOk: false,
    rsa: "absent",
    error: reason,
  };
}

export function runEvidenceVerifier(payload) {
  return new Promise((resolve) => {
    let child;
    try {
      child = spawn(process.env.PYTHON || "python3", [verifierPath], {
        stdio: ["pipe", "pipe", "pipe"],
        // The NVIDIA SDK writes verifier.log in the working directory. /tmp is writable by the container user.
        cwd: os.tmpdir(),
      });
    } catch {
      resolve(notRun("python-missing"));
      return;
    }
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
    }, 120000);
    let out = "";
    child.stdout.on("data", (chunk) => {
      out += chunk;
    });
    child.stderr.on("data", () => {
      // Verifier diagnostics can include quoted material. Do not write them to this service log.
    });
    child.on("error", () => {
      clearTimeout(timer);
      resolve(notRun("python-missing"));
    });
    child.on("close", () => {
      clearTimeout(timer);
      try {
        resolve(JSON.parse(out));
      } catch {
        resolve(notRun("verifier-output"));
      }
    });
    child.stdin.end(JSON.stringify(payload));
  });
}

function publicBody(extra) {
  return {
    provider: "chutes",
    stream: false,
    verified: false,
    model: configuredModel(),
    chuteId: "",
    confidentialCompute: false,
    attestationNonce: extra.attestationNonce || "",
    keyConfigured: Boolean(loadChutesKey()),
    instances: [],
    ...extra,
  };
}

export async function verifyChutesChannel(attestationNonce, excludeInstanceIds = []) {
  const exclude = new Set(
    (Array.isArray(excludeInstanceIds) ? excludeInstanceIds : []).filter((id) => typeof id === "string"),
  );
  if (!/^[0-9a-f]{64}$/.test(String(attestationNonce || ""))) {
    return { http: 400, body: publicBody({ reason: "bad-nonce", attestationNonce: "" }) };
  }
  const modelName = configuredModel();
  const catalog = await fetchCatalog(modelName);
  if (!catalog.ok) {
    return {
      http: 200,
      body: publicBody({ reason: catalog.reason, attestationNonce, model: modelName }),
    };
  }
  if (catalog.confidentialCompute !== true || !catalog.chuteId) {
    return {
      http: 200,
      body: publicBody({
        reason: catalog.confidentialCompute === true ? "chute-id-missing" : "confidential-compute-false",
        attestationNonce,
        model: catalog.model,
        chuteId: catalog.chuteId || "",
        confidentialCompute: false,
      }),
    };
  }
  const pinned = String(process.env.CHUTES_CHUTE_ID || "").trim();
  if (pinned && pinned !== catalog.chuteId) {
    return {
      http: 200,
      body: publicBody({
        reason: "chute-id-mismatch",
        attestationNonce,
        model: catalog.model,
        chuteId: catalog.chuteId,
        confidentialCompute: true,
      }),
    };
  }
  const key = loadChutesKey();
  if (!key) {
    return {
      http: 200,
      body: publicBody({
        reason: "key-missing",
        attestationNonce,
        model: catalog.model,
        chuteId: catalog.chuteId,
        confidentialCompute: true,
        keyConfigured: false,
      }),
    };
  }

  // Evidence uses the caller's attestation nonce and does not start the invocation-nonce clock.
  // Discovery is fetched after it, once, and that response is the only nonce source for the send.
  const evidenceStarted = Date.now();
  const evidence = await fetchEvidence(catalog.chuteId, attestationNonce, key);
  const evidenceMs = Date.now() - evidenceStarted;
  if (!evidence.ok) {
    console.error(`[TEE][CHUTES] Evidence fetch failed status=${evidence.status || "-"}`);
    return {
      http: 200,
      body: publicBody({
        reason: evidence.reason,
        attestationNonce,
        model: catalog.model,
        chuteId: catalog.chuteId,
        confidentialCompute: true,
      }),
    };
  }
  const discoveryStarted = Date.now();
  const discovery = await fetchInstances(catalog.chuteId, key);
  const discoveryMs = Date.now() - discoveryStarted;
  if (!discovery.ok) {
    console.error(`[TEE][CHUTES] Instance discovery failed status=${discovery.status || "-"}`);
    return {
      http: 200,
      body: publicBody({
        reason: discovery.reason,
        attestationNonce,
        model: catalog.model,
        chuteId: catalog.chuteId,
        confidentialCompute: true,
      }),
    };
  }

  const failed = new Set(evidence.failedInstanceIds);
  const evidenceById = new Map(
    evidence.evidence
      .filter((item) => item && typeof item.instance_id === "string")
      .map((item) => [item.instance_id, item]),
  );
  const instances = [];
  const attestStarted = Date.now();
  let checkedCount = 0;
  let bound = false;
  for (const inst of discovery.instances.slice(0, 16)) {
    if (exclude.has(inst.instanceId)) continue;
    if (failed.has(inst.instanceId)) {
      instances.push({
        instanceId: inst.instanceId,
        inFailedList: true,
        e2ePubkeyB64: "",
        quoteB64: "",
        dcapRan: false,
        dcapStatus: "not-run",
        debugDisabled: null,
        gpuRan: false,
        gpuOk: false,
        rsa: "absent",
        mrtd: "",
        reportDataHex: "",
        bindingMatch: false,
        accepted: false,
        reasons: ["in-failed-list"],
      });
      continue;
    }
    const invocationNonce = (inst.nonces || []).find((item) => usableInvocationNonce(item)) || "";
    if (!invocationNonce) continue;
    checkedCount += 1;
    const item = evidenceById.get(inst.instanceId);
    const quoteB64 = typeof item?.quote === "string" ? item.quote : "";
    let quoteBytes = new Uint8Array();
    try {
      quoteBytes = quoteB64 ? b64ToBytes(quoteB64) : new Uint8Array();
    } catch {
      quoteBytes = new Uint8Array();
    }
    const expected = await expectedReportData(attestationNonce, inst.e2ePubkeyB64);
    const checked = await runEvidenceVerifier({
      quote_b64: quoteB64,
      gpu_evidence: Array.isArray(item?.gpu_evidence) ? item.gpu_evidence : [],
      certificate_b64: typeof item?.certificate === "string" ? item.certificate : "",
      signature_b64: typeof item?.signature === "string" ? item.signature : "",
      attested_body_b64: typeof item?.attested_body === "string" ? item.attested_body : "",
      expected_report_data: expected,
    });
    const decision = await decideInstance({
      confidentialCompute: true,
      inFailedList: false,
      attestationNonce,
      e2ePubkeyB64: inst.e2ePubkeyB64,
      quoteBytes,
      dcapRan: checked.dcapRan === true,
      dcapStatus: typeof checked.dcapStatus === "string" ? checked.dcapStatus : "not-run",
      debugDisabled: checked.debugDisabled === true ? true : checked.debugDisabled === false ? false : null,
      gpuRan: checked.gpuRan === true,
      gpuOk: checked.gpuOk === true,
      rsa: checked.rsa === "passed" || checked.rsa === "failed" ? checked.rsa : "absent",
    });
    const reasons = [...decision.reasons];
    if (
      checked.reportDataFromQuote &&
      decision.reportDataHex &&
      checked.reportDataFromQuote !== decision.reportDataHex
    ) {
      reasons.push("verifier-disagreement");
    }
    const passed = decision.accepted && !reasons.includes("verifier-disagreement");
    if (passed) {
      bound = bindVerifiedInvocation({
        chuteId: catalog.chuteId,
        instanceId: inst.instanceId,
        nonce: invocationNonce,
        expiresAtMs: discovery.expiresAtMs,
      });
      if (!bound) reasons.push("nonce-window-closed");
    }
    instances.push({
      instanceId: inst.instanceId,
      inFailedList: false,
      e2ePubkeyB64: inst.e2ePubkeyB64,
      quoteB64,
      dcapRan: checked.dcapRan === true,
      dcapStatus: typeof checked.dcapStatus === "string" ? checked.dcapStatus : "not-run",
      debugDisabled: checked.debugDisabled === true ? true : checked.debugDisabled === false ? false : null,
      gpuRan: checked.gpuRan === true,
      gpuOk: checked.gpuOk === true,
      rsa: checked.rsa === "passed" || checked.rsa === "failed" ? checked.rsa : "absent",
      mrtd: typeof checked.mrtd === "string" ? checked.mrtd : "",
      reportDataHex: decision.reportDataHex,
      bindingMatch: decision.bindingMatch,
      accepted: passed && bound,
      reasons,
    });
    // One discovery response is the source of truth. Stop once its nonce is bound,
    // or once that nonce is already inside the last 5s of its Chutes lifetime.
    if (passed) break;
  }
  const attestMs = Date.now() - attestStarted;

  const accepted = instances.filter((item) => item.accepted).length;
  for (const item of instances) {
    if (item.accepted && item.instanceId) {
      console.log(`[TEE][CHUTES] accepted-instance ${item.instanceId}`);
    }
  }
  console.log(
    `[TEE][CHUTES] verify-timing evidence_ms=${evidenceMs} discovery_ms=${discoveryMs} attest_ms=${attestMs} checked=${checkedCount} bound=${bound ? 1 : 0}`,
  );
  console.log(
    `[TEE][CHUTES] verify model=${catalog.model} chute=${catalog.chuteId} discovered=${discovery.instances.length} failedList=${failed.size} accepted=${accepted} key not logged, user content not decrypted`,
  );
  return {
    http: 200,
    body: publicBody({
      reason: accepted ? "ok" : instances.length ? "no-verified-instance" : "no-instance",
      verified: accepted > 0,
      attestationNonce,
      model: catalog.model,
      chuteId: catalog.chuteId,
      confidentialCompute: true,
      keyConfigured: true,
      instances,
    }),
  };
}

export async function invokeChutesCiphertext(body) {
  const key = loadChutesKey();
  if (!key) return { http: 503, body: { error: "key-missing" } };
  const chuteId = String(body?.chuteId || "");
  const instanceId = String(body?.instanceId || "");
  const ciphertextB64 = String(body?.ciphertext || "");
  if (body?.stream !== false || body?.e2ePath !== "/v1/chat/completions") {
    return { http: 400, body: { error: "bad_envelope" } };
  }
  let ciphertext;
  try {
    ciphertext = Buffer.from(ciphertextB64, "base64");
  } catch {
    return { http: 400, body: { error: "bad_ciphertext" } };
  }
  if (ciphertext.length < 1116) return { http: 400, body: { error: "bad_ciphertext" } };

  if (/^[0-9a-f-]{36}$/i.test(instanceId)) {
    console.log(`[TEE][CHUTES] attempt instance=${instanceId}`);
  }
  // The nonce comes from the discovery response that was attested. A new sample is not fetched.
  const claimed = claimVerifiedInvocation(chuteId, instanceId);
  if (!claimed.ok) {
    if (/^[0-9a-f-]{36}$/i.test(instanceId)) {
      console.error(`[TEE][CHUTES] attempt instance=${instanceId} result=unavailable`);
    }
    return {
      http: 409,
      body: { error: claimed.reason === "expired" ? "nonce_expired" : "instance_unavailable" },
    };
  }
  const forwarded = await forwardInvoke({ chuteId, instanceId, nonce: claimed.nonce, ciphertext });
  if (!forwarded.ok) {
    const status = forwarded.status || 502;
    if (status === 403 || status === 409) {
      if (/^[0-9a-f-]{36}$/i.test(instanceId)) {
        console.error(`[TEE][CHUTES] attempt instance=${instanceId} result=unavailable`);
      }
      return { http: 409, body: { error: status === 403 ? "nonce_expired" : "instance_unavailable" } };
    }
    return { http: status, body: { error: forwarded.reason || "chutes_invoke_failed" } };
  }
  const forwardId = crypto.randomUUID();
  console.log(
    `[TEE][CHUTES] forward instance=${instanceId} bytes=${ciphertext.length} responseBytes=${forwarded.ciphertext.length} request body not decrypted`,
  );
  return {
    http: 200,
    body: {
      stream: false,
      provider: "chutes",
      encrypted: true,
      instanceId,
      chuteId,
      ciphertext: Buffer.from(forwarded.ciphertext).toString("base64"),
      forwardId,
    },
  };
}
