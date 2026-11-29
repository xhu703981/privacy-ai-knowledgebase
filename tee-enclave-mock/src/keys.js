/**
 * 飞地密钥。
 *
 * 演示策略：不把私钥写入磁盘。每次启动用 TEE_KEY_SEED 做 SHA-256，
 * 再派生 X25519（加密）和 Ed25519（证明 / 回执签名）种子，重建同一对密钥。
 * 种子不变，公钥就不变，因此可以提前钉扎到 trust/pinned-public.json。
 *
 * 真实 TEE 应换成硬件密封的随机密钥，并删除这条派生路径。
 * 替换点就是本文件的 loadKeys()。
 */
import crypto from "node:crypto";

export const MEASUREMENT = "privacy-ai-blind-router/tee-enclave-mock/v1";
export const SIGNER = "privacy-ai-blind-router/mock-vendor-signer/v1";
export const DEFAULT_SEED = "privacy-ai-blind-router-demo-v1";

const X25519_PKCS8_PREFIX = Buffer.from("302e020100300506032b656e04220420", "hex");
const ED25519_PKCS8_PREFIX = Buffer.from("302e020100300506032b657004220420", "hex");

function sha256(bytes) {
  return crypto.createHash("sha256").update(bytes).digest();
}

export function deriveMaterial(seedString = DEFAULT_SEED) {
  const seed = sha256(Buffer.from(seedString, "utf8"));
  const x25519Seed = sha256(Buffer.concat([seed, Buffer.from("x25519-enc-v1", "utf8")]));
  const ed25519Seed = sha256(Buffer.concat([seed, Buffer.from("ed25519-sign-v1", "utf8")]));
  const x25519Pkcs8 = Buffer.concat([X25519_PKCS8_PREFIX, x25519Seed]);
  const ed25519Pkcs8 = Buffer.concat([ED25519_PKCS8_PREFIX, ed25519Seed]);
  const xPriv = crypto.createPrivateKey({ key: x25519Pkcs8, format: "der", type: "pkcs8" });
  const edPriv = crypto.createPrivateKey({ key: ed25519Pkcs8, format: "der", type: "pkcs8" });
  const encryptionPublicKey = crypto
    .createPublicKey(xPriv)
    .export({ type: "spki", format: "der" })
    .subarray(-32)
    .toString("base64");
  const verifyingKey = crypto
    .createPublicKey(edPriv)
    .export({ type: "spki", format: "der" })
    .subarray(-32)
    .toString("base64");
  const mrEnclave = sha256(Buffer.from(MEASUREMENT, "utf8")).toString("hex");
  const mrSigner = sha256(Buffer.from(SIGNER, "utf8")).toString("hex");
  const hardwareFingerprint = sha256(
    Buffer.from(`${mrEnclave}|${mrSigner}|MOCK_TDX`, "utf8"),
  ).toString("hex");
  return {
    seedId: seedString,
    x25519Pkcs8,
    ed25519Pkcs8,
    encryptionPublicKey,
    verifyingKey,
    mrEnclave,
    mrSigner,
    hardwareFingerprint,
    measurementDescriptor: MEASUREMENT,
    signerDescriptor: SIGNER,
  };
}

export function loadKeys() {
  return deriveMaterial(process.env.TEE_KEY_SEED || DEFAULT_SEED);
}
