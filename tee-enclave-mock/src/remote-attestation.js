/**
 * Remote attestation is extra status only.
 * The encryption public key and quote.format stay on the pinned mock-v1 so the green shield does not drop when a vendor endpoint flaps.
 * A missing configuration or a failed fetch is labeled as a fallback. The demo attestation is not described as a real Phala or NEAR call.
 */
import crypto from "node:crypto";
import { mockModeEnabled } from "./mode.js";

export function remoteAttestationTarget() {
  if (mockModeEnabled() === true) return null;
  if (process.env.ATTESTATION_URL) {
    return {
      url: process.env.ATTESTATION_URL,
      key: process.env.ATTESTATION_API_KEY || process.env.PHALA_API_KEY || process.env.NEAR_AI_API_KEY || "",
      source: "configured",
    };
  }
  const provider = (process.env.TEE_PROVIDER || "").toLowerCase();
  if (provider === "phala-redpill" && process.env.PHALA_API_KEY) {
    const base = (process.env.PHALA_BASE_URL || "https://api.redpill.ai/v1").replace(/\/$/, "");
    return {
      url: process.env.PHALA_ATTESTATION_URL || `${base}/aci/attestation`,
      key: process.env.PHALA_API_KEY,
      source: "phala-redpill",
    };
  }
  if ((provider === "near-ai" || provider === "near") && process.env.NEAR_ATTESTATION_URL && process.env.NEAR_AI_API_KEY) {
    return {
      url: process.env.NEAR_ATTESTATION_URL,
      key: process.env.NEAR_AI_API_KEY,
      source: "near-ai",
    };
  }
  return null;
}

export async function fetchRemoteAttestation() {
  const target = remoteAttestationTarget();
  if (!target) {
    return { status: "not-configured", source: "mock-v1" };
  }
  const nonce = crypto.randomBytes(32).toString("hex");
  const joiner = target.url.includes("?") ? "&" : "?";
  const full = target.url.includes("nonce=") ? target.url : `${target.url}${joiner}nonce=${nonce}`;
  try {
    const headers = { Accept: "application/json" };
    if (target.key) headers.Authorization = `Bearer ${target.key}`;
    const response = await fetch(full, { headers, signal: AbortSignal.timeout(4000) });
    if (!response.ok) {
      console.warn(`[TEE][ATTESTATION] Remote attestation returned HTTP ${response.status}. Fell back to mock-v1. The response body was not logged.`);
      return { status: "fallback", source: "mock-v1", reason: "remote-http" };
    }
    const report = await response.json();
    const digest =
      typeof report?.workload_keyset_digest === "string" ? report.workload_keyset_digest.slice(0, 128) : "";
    const teeType = String(report?.attestation?.tee_type || report?.tee_type || "remote").slice(0, 64);
    console.log(
      `[TEE][ATTESTATION] Fetched a remote report source=${target.source} tee=${teeType}. The encryption channel still uses the demo enclave key. The remote report is not the verification root.`,
    );
    return { status: "fetched", source: target.source, teeType, digest, nonce };
  } catch {
    console.warn("[TEE][ATTESTATION] Remote attestation is unavailable. Fell back to mock-v1.");
    return { status: "fallback", source: "mock-v1", reason: "remote-unavailable" };
  }
}
