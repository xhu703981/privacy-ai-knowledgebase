/**
 * Browser-side Chutes check.
 * Port 8641 may run DCAP and GPU, but the green shield lights only after this file runs the same decideInstance again.
 * Port 8641 cannot swap the encryption public key: report_data is extracted here from the quote bytes.
 */
import { b64ToBytes } from "@protocol";
import { decideInstance } from "@chutes-bind";

export type ChutesInstanceWire = {
  instanceId?: string;
  inFailedList?: boolean;
  e2ePubkeyB64?: string;
  quoteB64?: string;
  dcapRan?: boolean;
  dcapStatus?: string;
  debugDisabled?: boolean | null;
  gpuRan?: boolean;
  gpuOk?: boolean;
  rsa?: string;
  mrtd?: string;
  reportDataHex?: string;
};

export type ChutesVerifyWire = {
  provider?: string;
  reason?: string;
  model?: string;
  chuteId?: string;
  confidentialCompute?: boolean;
  attestationNonce?: string;
  keyConfigured?: boolean;
  instances?: ChutesInstanceWire[];
};

export type ChutesView = {
  fingerprint: string;
  detail: string;
  claim: string;
  inference: string;
  passed: boolean;
};

export type ChutesSession = {
  model: string;
  chuteId: string;
  instanceId: string;
  e2ePubkeyB64: string;
  view: ChutesView;
};

type Reviewed = {
  item: ChutesInstanceWire;
  reasons: string[];
  accepted: boolean;
  bindingMatch: boolean;
  reportDataHex: string;
};

const FAIL_CLAIM = "Cryptographic attestation did not pass. Well-formed evidence is not a DCAP pass.";

function dcapText(item: ChutesInstanceWire | undefined, bindingOk: boolean) {
  if (!item || item.dcapRan !== true) return "Intel TDX DCAP: not run";
  const status = item.dcapStatus || "unknown";
  if (!bindingOk || status !== "UpToDate") {
    return `Intel TDX DCAP: the node reported ${status}; the browser did not accept it as a pass`;
  }
  return "Intel TDX DCAP: ran, status UpToDate";
}

function debugText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.debugDisabled === true) {
    return accepted ? "TD debug: disabled" : "TD debug: the node reported disabled; the browser did not accept the bundle";
  }
  if (item?.debugDisabled === false) return "TD debug: not disabled";
  return "TD debug: not confirmed disabled";
}

function gpuText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.gpuRan !== true) return "NVIDIA GPU: not run";
  if (item.gpuOk === true) {
    return accepted ? "NVIDIA GPU: ran and passed" : "NVIDIA GPU: the node reported a pass; the browser did not accept the bundle";
  }
  return "NVIDIA GPU: ran and did not pass";
}

function rsaText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.rsa === "passed") {
    return accepted ? "Key-possession signature: checked" : "Key-possession signature: the node reported it checked; the browser did not accept the bundle";
  }
  if (item?.rsa === "failed") return "Key-possession signature: failed";
  return "Key-possession signature: absent, which is not a pass";
}

function reasonText(reason: string | undefined) {
  if (reason === "key-missing") return "8641 has no Chutes API key. Evidence was not fetched.";
  if (reason === "catalog-unavailable") return "The model catalog was not retrieved. A TEE name is not enough.";
  if (reason === "model-not-in-catalog") return "That model is not in the catalog.";
  if (reason === "confidential-compute-false") return "Catalog confidential_compute is not true.";
  if (reason === "chute-id-mismatch") return "The configured chute id does not match the catalog. Stopped.";
  if (reason === "discovery-unavailable") return "Instance discovery did not succeed.";
  if (reason === "evidence-unavailable") return "Remote evidence was not retrieved.";
  if (reason === "no-instance") return "No instance was available to check.";
  if (reason === "no-verified-instance") return "No instance passed every check.";
  if (reason === "nonce-echo-mismatch") return "The attestation nonce echo does not match the value generated in the browser.";
  return "";
}

export function describeChutes(input: {
  body: ChutesVerifyWire | null;
  reviewed: Reviewed[];
  accepted: boolean;
  nonceOk: boolean;
}): ChutesView {
  const body = input.body;
  const winner = input.reviewed.find((row) => row.accepted);
  const focus = winner || input.reviewed.find((row) => row.item.inFailedList !== true) || input.reviewed[0];
  const dropped = input.reviewed.filter((row) => !row.accepted).length;
  const bindingOk = Boolean(focus?.bindingMatch);
  const lines = [
    `Catalog confidential_compute: ${body?.confidentialCompute === true ? "yes" : body?.confidentialCompute === false ? "no" : "unknown"}`,
    `Attestation nonce: ${input.nonceOk ? "64 hex characters generated in the browser, echo matches" : "echo does not match"}`,
    dcapText(focus?.item, bindingOk && input.accepted),
    debugText(focus?.item, input.accepted),
    `report_data binding: ${bindingOk ? "the browser recomputed the same value" : "the browser recomputed it and it does not match"}`,
    gpuText(focus?.item, input.accepted),
    rsaText(focus?.item, input.accepted),
    `Model: ${body?.model || "—"}`,
    `Chute: ${body?.chuteId || "—"}`,
    `Instance: ${winner?.item.instanceId || "no instance is available to encrypt to"}`,
    focus?.item.mrtd ? `MRTD: ${focus.item.mrtd}` : "MRTD: not returned",
    `Instances that did not pass: ${dropped}`,
    reasonText(body?.reason),
  ].filter(Boolean);

  if (input.accepted && winner) {
    return {
      fingerprint: winner.reportDataHex || "—",
      detail: lines.join("\n"),
      claim: "Intel DCAP status is UpToDate and the NVIDIA GPU attestation passed.",
      inference: `Chutes · ${body?.model || "—"} · instance ${winner.item.instanceId} · Intel TDX + NVIDIA confidential computing`,
      passed: true,
    };
  }
  return {
    fingerprint: "Not established. Chutes mode is on, and the demo enclave key was not used.",
    detail: lines.join("\n"),
    claim: FAIL_CLAIM,
    inference: "Chutes mode is on. Intel TDX and NVIDIA attestation did not finish. No model was called.",
    passed: false,
  };
}

export async function assessChutesVerify(localNonce: string, body: ChutesVerifyWire | null, exclude?: ReadonlySet<string>) {
  const nonceOk = Boolean(body) && body?.provider === "chutes" && body.attestationNonce === localNonce;
  const reviewed: Reviewed[] = [];
  if (nonceOk && body) {
    for (const item of body.instances || []) {
      let quoteBytes: Uint8Array<ArrayBufferLike> = new Uint8Array();
      try {
        quoteBytes = item.quoteB64 ? b64ToBytes(item.quoteB64) : new Uint8Array();
      } catch {
        quoteBytes = new Uint8Array();
      }
      const decision = await decideInstance({
        confidentialCompute: body.confidentialCompute === true,
        inFailedList: item.inFailedList === true,
        attestationNonce: localNonce,
        e2ePubkeyB64: item.e2ePubkeyB64 || "",
        quoteBytes,
        dcapRan: item.dcapRan === true,
        dcapStatus: item.dcapStatus || "",
        debugDisabled: item.debugDisabled === true ? true : item.debugDisabled === false ? false : null,
        gpuRan: item.gpuRan === true,
        gpuOk: item.gpuOk === true,
        rsa: item.rsa === "passed" || item.rsa === "failed" ? item.rsa : "absent",
      });
      const reasons = [...decision.reasons];
      if (item.reportDataHex && decision.reportDataHex && item.reportDataHex !== decision.reportDataHex) {
        reasons.push("verifier-disagreement");
      }
      reviewed.push({
        item,
        reasons,
        accepted: decision.accepted && !reasons.includes("verifier-disagreement") && item.inFailedList !== true,
        bindingMatch: decision.bindingMatch,
        reportDataHex: decision.reportDataHex,
      });
    }
  }
  const skipped = exclude ?? new Set<string>();
  const ranked = reviewed.map((row) => (skipped.has(row.item.instanceId || "") ? { ...row, accepted: false } : row));
  const winner = ranked.find((row) => row.accepted);
  const accepted = Boolean(
    winner &&
      body?.confidentialCompute === true &&
      typeof winner.item.e2ePubkeyB64 === "string" &&
      winner.item.e2ePubkeyB64.length > 0 &&
      typeof winner.item.instanceId === "string",
  );
  const view = describeChutes({
    body: nonceOk ? body : { ...(body || {}), reason: body?.reason || "nonce-echo-mismatch" },
    reviewed: ranked,
    accepted,
    nonceOk,
  });
  const session: ChutesSession | null =
    accepted && winner && body
      ? {
          model: body.model || "",
          chuteId: body.chuteId || "",
          instanceId: winner.item.instanceId || "",
          e2ePubkeyB64: winner.item.e2ePubkeyB64 || "",
          view,
        }
      : null;
  return { accepted, session, view };
}
