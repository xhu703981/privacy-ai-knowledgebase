/**
 * 按 TEE_KEY_SEED（默认与 .env.example 相同）派生公钥，并写成前端钉扎文件。
 * 只写公钥和测量值，不写私钥。
 *
 *   node scripts/derive-trust.mjs
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { deriveMaterial, DEFAULT_SEED } from "../tee-enclave-mock/src/keys.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const seed = process.env.TEE_KEY_SEED || DEFAULT_SEED;
const material = deriveMaterial(seed);
const pin = {
  seedId: material.seedId,
  note: "只含公钥与测量值。浏览器用它校验飞地证明。改 TEE_KEY_SEED 后必须重新生成本文件并重建前端。",
  encryptionAlgorithm: "X25519-HKDF-SHA256-AES-256-GCM",
  encryptionPublicKey: material.encryptionPublicKey,
  verifyingKey: material.verifyingKey,
  mrEnclave: material.mrEnclave,
  mrSigner: material.mrSigner,
  hardwareFingerprint: material.hardwareFingerprint,
  measurementDescriptor: material.measurementDescriptor,
  signerDescriptor: material.signerDescriptor,
};

const targets = [
  path.join(root, "trust", "pinned-public.json"),
  path.join(root, "frontend", "public", "pinned-trust.json"),
  path.join(root, "frontend", "src", "trust", "pinned-trust.json"),
];

for (const target of targets) {
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, `${JSON.stringify(pin, null, 2)}\n`);
  console.log(`wrote ${path.relative(root, target)}`);
}
console.log(`encryptionPublicKey ${pin.encryptionPublicKey}`);
console.log(`verifyingKey        ${pin.verifyingKey}`);
console.log(`hardwareFingerprint ${pin.hardwareFingerprint}`);
