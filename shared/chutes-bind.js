/**
 * Chutes 证明绑定。浏览器和 8641 用同一份算法。
 *
 * 这里不做 DCAP，也不做 GPU 验签。形状正确不是通过。
 * report_data 的算法按官方说明：SHA256(证明随机数的十六进制字符串 + E2E 公钥的 Base64 字符串)。
 * 哈希的是这两段文字本身，不是把它们解码之后的字节。
 */
import { b64ToBytes, canonicalJson, sha256Hex, simulatedTxHash } from "./protocol.js";

export const MLKEM768_PUBLIC_BYTES = 1184;

export async function expectedReportData(attestationNonce, e2ePubkeyB64) {
  return sha256Hex(`${attestationNonce}${e2ePubkeyB64}`);
}

/** TD report 从 quote 的第 48 字节开始；report_data 在 TD report 的 520:584。取前 32 字节的十六进制。 */
export function extractReportDataHex(quoteBytes) {
  const quote = quoteBytes instanceof Uint8Array ? quoteBytes : new Uint8Array(quoteBytes || []);
  if (quote.length < 632) return "";
  const reportData = quote.subarray(48 + 520, 48 + 584);
  return [...reportData].map((byte) => byte.toString(16).padStart(2, "0")).join("").slice(0, 64);
}

/**
 * td_attributes 是小端序十六进制。bit 0 为 1 表示 TD debug 打开。
 * 空字符串或无法解析时返回 null。null 不是“已关闭”。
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
 * 每一项都要实际成立。缺 RSA 材料、DCAP 没跑、debug 未知，都是拒绝。
 * 调用方必须传入浏览器或本进程自己算出的 quote 字节，不能只信一个布尔值。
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
    // 只有密码学校验真正成功才算。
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

/** 比对的是密文摘要，不是对用户明文的签名。 */
export async function compareChutesAnchor(record, stored) {
  if (!stored || typeof stored.receiptSha256 !== "string" || typeof stored.txHash !== "string") return "missing";
  const local = await chutesForwardDigest(record);
  if (local !== stored.receiptSha256) return "mismatch";
  if (stored.mode === "evm") return "verified";
  const expected = await simulatedTxHash(local);
  return stored.txHash === expected ? "verified" : "mismatch";
}
