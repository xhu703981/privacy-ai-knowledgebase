/**
 * Derive public keys from TEE_KEY_SEED (the same default as .env.example) and write the frontend pin files.
 * Writes public keys and measurements only. Does not write a private key.
 * The derivation runs in the Python enclave package.
 *
 *   node scripts/derive-trust.mjs
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const venvPython = path.join(root, "tee-enclave-mock/.venv/bin/python");
const pythonBin = process.env.PYTHON || (fs.existsSync(venvPython) ? venvPython : "python3");
const seed = process.env.TEE_KEY_SEED || "privacy-ai-blind-router-demo-v1";
const derived = spawnSync(pythonBin, ["-m", "tee_enclave.keys"], {
  cwd: root,
  encoding: "utf8",
  env: {
    ...process.env,
    PYTHONPATH: path.join(root, "tee-enclave-mock/src"),
    TEE_KEY_SEED: seed,
  },
});
if (derived.status !== 0) {
  console.error(derived.stderr || "Could not derive the public keys.");
  process.exit(derived.status || 1);
}
const material = JSON.parse(derived.stdout);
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
