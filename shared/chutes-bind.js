/**
 * Chutes attestation binding. The browser and port 8641 use this same algorithm.
 *
 * This file does not run DCAP or GPU signature checks. A well-formed bundle is not a pass.
 * report_data is SHA256 of the attestation nonce hex string concatenated with the E2E public key Base64 string.
 * The hash covers those two strings themselves, not the bytes after decoding them.
 */
import { b64ToBytes, canonicalJson, sha256Hex, simulatedTxHash } from "./protocol.js";

export const MLKEM768_PUBLIC_BYTES = 1184;

export async function expectedReportData(attestationNonce, e2ePubkeyB64) {
  return sha256Hex(`${attestationNonce}${e2ePubkeyB64}`);
}

/** The TD report starts at quote byte 48. report_data is TD report bytes 520:584. Keep the first 32 bytes as hex. */
export function extractReportDataHex(quoteBytes) {
  const quote = quoteBytes instanceof Uint8Array ? quoteBytes : new Uint8Array(quoteBytes || []);
  if (quote.length < 632) return "";
  const reportData = quote.subarray(48 + 520, 48 + 584);
  return [...reportData].map((byte) => byte.toString(16).padStart(2, "0")).join("").slice(0, 64);
}

/**
 * td_attributes is little-endian hex. Bit 0 set means TD debug is on.
 * An empty or unparseable value returns null. null is not "debug is off".
 */
export function debugDisabledFromAttributes(tdAttributesHex) {
  const clean = String(tdAttributesHex || "").trim();
  if (!/^[0-9a-fA-F]+$/.test(clean) || clean.length % 2 !== 0) return null;
  const bytes = new Uint8Array(clean.length / 2);
  for (let i = 0; i < bytes.length; i += 1) bytes[i] = Number.parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  return (bytes[0] & 1) === 0;
}

function pushReason(reasons, code) {
  if (!reasons.includes(code)) reasons.push(code);
}

/**
 * Every check has to have actually succeeded. Missing RSA material, a DCAP check that did not run, and an unknown debug bit are all rejections.
 * The caller must pass quote bytes it computed itself. A boolean from another process is not enough.
 */
export async function decideInstance(input) {
  const reasons = [];
  const nonce = String(input.attestationNonce || "");
  const pubkey = String(input.e2ePubkeyB64 || "");
  if (input.confidentialCompute !== true) pushReason(reasons, "confidential-compute-false");
  if (input.inFailedList === true) pushReason(reasons, "in-failed-list");
  if (!/^[0-9a-f]{64}$/.test(nonce)) pushReason(reasons, "bad-nonce");

  let pubkeyBytes = null;
  try {
    pubkeyBytes = pubkey ? b64ToBytes(pubkey) : null;
  } catch {
    pubkeyBytes = null;
  }
  if (!pubkeyBytes || pubkeyBytes.length !== MLKEM768_PUBLIC_BYTES) pushReason(reasons, "bad-pubkey");

  const quote = input.quoteBytes instanceof Uint8Array ? input.quoteBytes : new Uint8Array();
  const reportDataHex = quote.length >= 632 ? extractReportDataHex(quote) : "";
  if (quote.length < 632) pushReason(reasons, "quote-too-short");

  const expected = reasons.includes("bad-nonce") || reasons.includes("bad-pubkey")
    ? ""
    : await expectedReportData(nonce, pubkey);
  const bindingMatch = Boolean(expected) && reportDataHex === expected;
  if (!bindingMatch) pushReason(reasons, "report-data-mismatch");

  if (input.dcapRan !== true) pushReason(reasons, "dcap-not-run");
  else if (input.dcapStatus !== "UpToDate") pushReason(reasons, "dcap-status");

  if (input.debugDisabled !== true) {
    pushReason(reasons, input.debugDisabled === false ? "debug-enabled" : "debug-unknown");
  }
  if (input.gpuRan !== true) pushReason(reasons, "gpu-not-run");
  else if (input.gpuOk !== true) pushReason(reasons, "gpu-failed");

  if (input.rsa === "passed") {
    // Only a cryptographic verification that actually succeeded counts.
  } else if (input.rsa === "failed") pushReason(reasons, "rsa-failed");
  else pushReason(reasons, "rsa-absent");

  return {
    accepted: reasons.length === 0,
    reasons,
    reportDataHex,
    expectedReportData: expected,
    bindingMatch,
  };
}

export function chutesForwardRecord(fields) {
  return {
    type: "chutes-ciphertext-forward-v1",
    forwardId: fields.forwardId,
    requestSha256: fields.requestSha256,
    responseSha256: fields.responseSha256,
    instanceId: fields.instanceId,
    chuteId: fields.chuteId,
  };
}

export async function chutesForwardDigest(record) {
  return sha256Hex(canonicalJson(record));
}

/** Compare ciphertext digests. This is not a signature over user plaintext. */
export async function compareChutesAnchor(record, stored) {
  if (!stored || typeof stored.receiptSha256 !== "string" || typeof stored.txHash !== "string") return "missing";
  const local = await chutesForwardDigest(record);
  if (local !== stored.receiptSha256) return "mismatch";
  if (stored.mode === "evm") return "verified";
  const expected = await simulatedTxHash(local);
  return stored.txHash === expected ? "verified" : "mismatch";
}
