/**
 * Derive public keys from TEE_KEY_SEED (the same default as .env.example) and write the frontend pin files.
 * Writes public keys and measurements only. Does not write a private key.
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
  note: "Public keys and measurements only. The browser uses this file to verify enclave attestation. After changing TEE_KEY_SEED, regenerate this file and rebuild the frontend.",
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
