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

export async function verifyChutesChannel(attestationNonce) {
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

  const discovery = await fetchInstances(catalog.chuteId, key);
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
  const evidence = await fetchEvidence(catalog.chuteId, attestationNonce, key);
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

  const failed = new Set(evidence.failedInstanceIds);
  const evidenceById = new Map(
    evidence.evidence
      .filter((item) => item && typeof item.instance_id === "string")
      .map((item) => [item.instance_id, item]),
  );
  const instances = [];
  for (const inst of discovery.instances.slice(0, 16)) {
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
      accepted: decision.accepted && !reasons.includes("verifier-disagreement"),
      reasons,
    });
  }

  const accepted = instances.filter((item) => item.accepted).length;
  for (const item of instances) {
    if (item.accepted && item.instanceId) {
      console.log(`[TEE][CHUTES] accepted-instance ${item.instanceId}`);
    }
  }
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
  const discovery = await fetchInstances(chuteId, key);
  if (!discovery.ok) return { http: 502, body: { error: "discovery-unavailable" } };
  const instance = discovery.instances.find((item) => item.instanceId === instanceId);
  const nonce = instance?.nonces?.[0];
  if (!instance || !nonce) {
    if (/^[0-9a-f-]{36}$/i.test(instanceId)) {
      console.error(`[TEE][CHUTES] attempt instance=${instanceId} result=unavailable`);
    }
    return { http: 409, body: { error: "instance_unavailable" } };
  }
  const forwarded = await forwardInvoke({ chuteId, instanceId, nonce, ciphertext });
  if (!forwarded.ok) {
    return { http: forwarded.status || 502, body: { error: forwarded.reason || "chutes_invoke_failed" } };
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
