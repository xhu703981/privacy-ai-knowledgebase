/**
 * Shared cryptography for the browser and tee-enclave-mock.
 *
 * Web Crypto only (globalThis.crypto.subtle):
 *   - the browser uses the platform API and no third-party cipher library for this path;
 *   - the mock enclave imports the same file, so both sides produce the same bytes.
 *
 * v1, in order:
 *   1. The enclave holds a long-term X25519 key. The public key is in the attestation. The private key stays in the enclave process.
 *   2. The browser generates an ephemeral X25519 key pair per question. The private key never leaves page memory.
 *   3. X25519 ECDH produces a 32-byte shared secret.
 *   4. HKDF-SHA256 derives the AES-256-GCM key. Request and response use different info labels, so one secret yields two keys.
 *   5. AES-GCM additional data is the ephemeral public key. Moving the ciphertext onto another key fails authentication.
 *   6. The whole payload is encrypted and decrypted at once. stream is false.
 *   7. The enclave signs the attestation and the zero-retention receipt with one Ed25519 key.
 *      The browser trusts only the verifying key pinned at build time, not a key carried in the response.
 */

const subtle = globalThis.crypto.subtle;
const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder();

export const REQUEST_INFO = "pabr-request-v1";
export const RESPONSE_INFO = "pabr-response-v1";
export const HKDF_SALT = "pabr-v1";

/** Sort object keys so the signed bytes do not depend on insertion order. Do not switch this to JSON.stringify. */
export function canonicalJson(value) {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  const keys = Object.keys(value)
    .filter((key) => value[key] !== undefined)
    .sort();
  return `{${keys
    .map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`)
    .join(",")}}`;
}

export function bytesToB64(bytes) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let binary = "";
  for (let i = 0; i < arr.length; i += 1) binary += String.fromCharCode(arr[i]);
  return btoa(binary);
}

export function b64ToBytes(b64) {
  const binary = atob(b64);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

export async function sha256Hex(data) {
  const bytes = data instanceof Uint8Array ? data : textEncoder.encode(String(data));
  const digest = await subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function payloadBytes(payload) {
  return textEncoder.encode(canonicalJson(payload));
}

async function importX25519Public(raw) {
  return subtle.importKey("raw", raw, { name: "X25519" }, false, []);
}

export async function importX25519PrivatePkcs8(pkcs8) {
  return subtle.importKey("pkcs8", pkcs8, { name: "X25519" }, false, ["deriveBits"]);
}

export async function importEd25519PrivatePkcs8(pkcs8) {
  return subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, false, ["sign"]);
}

export async function importEd25519Public(rawOrB64) {
  const raw = typeof rawOrB64 === "string" ? b64ToBytes(rawOrB64) : rawOrB64;
  if (raw.length !== 32) {
    throw new Error(`Ed25519 public key must be 32 bytes, received ${raw.length}`);
  }
  return subtle.importKey("raw", raw, { name: "Ed25519" }, false, ["verify"]);
}

/** Called before each send. The returned privateKey stays in memory for this request only. */
export async function generateEphemeral() {
  const keyPair = await subtle.generateKey({ name: "X25519" }, true, ["deriveBits"]);
  const publicRaw = new Uint8Array(await subtle.exportKey("raw", keyPair.publicKey));
  return {
    privateKey: keyPair.privateKey,
    publicRaw,
    publicB64: bytesToB64(publicRaw),
  };
}

async function deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel) {
  const theirPublic = await importX25519Public(theirPublicRaw);
  // X25519: local private key x peer public key = shared secret. Both sides must derive the same 32 bytes.
  const shared = await subtle.deriveBits(
    { name: "X25519", public: theirPublic },
    myPrivateKey,
    256,
  );
  const hkdfKey = await subtle.importKey("raw", shared, "HKDF", false, ["deriveBits"]);
  const aesRaw = await subtle.deriveBits(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: textEncoder.encode(HKDF_SALT),
      info: textEncoder.encode(infoLabel),
    },
    hkdfKey,
    256,
  );
  return subtle.importKey("raw", aesRaw, { name: "AES-GCM" }, false, ["encrypt", "decrypt"]);
}

/**
 * Encrypt one JSON object.
 * myPrivateKey: the browser ephemeral private key, or the enclave long-term private key.
 * theirPublicRaw: the peer X25519 public key, 32 raw bytes.
 * aadBytes: the browser ephemeral public key. Request and response use the same AAD.
 */
export async function seal({ myPrivateKey, theirPublicRaw, payload, aadBytes, infoLabel }) {
  const aesKey = await deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel);
  const iv = globalThis.crypto.getRandomValues(new Uint8Array(12));
  const ciphertext = new Uint8Array(
    await subtle.encrypt(
      { name: "AES-GCM", iv, additionalData: aadBytes },
      aesKey,
      payloadBytes(payload),
    ),
  );
  return {
    nonce: bytesToB64(iv),
    ciphertext: bytesToB64(ciphertext),
  };
}

/** Decrypt and JSON.parse. A bad key, AAD, or ciphertext throws. The caller must fail closed. */
export async function openSeal({ myPrivateKey, theirPublicRaw, nonceB64, ciphertextB64, aadBytes, infoLabel }) {
  const aesKey = await deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel);
  const iv = b64ToBytes(nonceB64);
  const ciphertext = b64ToBytes(ciphertextB64);
  const plain = await subtle.decrypt(
    { name: "AES-GCM", iv, additionalData: aadBytes },
    aesKey,
    ciphertext,
  );
  return JSON.parse(textDecoder.decode(plain));
}

export async function signBytes(privateKey, bytes) {
  const signature = await subtle.sign({ name: "Ed25519" }, privateKey, bytes);
  return new Uint8Array(signature);
}

export async function verifyBytes(publicKey, bytes, signature) {
  return subtle.verify({ name: "Ed25519" }, publicKey, signature, bytes);
}

/**
 * Verify an enclave attestation. On failure the caller must keep chat closed.
 *
 * A real TEE replaces the quote.format === "mock-v1" check with DCAP or Phala verification.
 * Keep the three checks: signature, measurements, and reportData bound to the public key.
 * The verifying key comes from the caller's pin, not from the report.
 */
export async function verifyAttestation(report, pin) {
  if (!report || typeof report !== "object" || typeof report.signature !== "string") {
    return { ok: false, reason: "Attestation is missing a signature" };
  }
  const { signature, ...body } = report;
  if (body.version !== "1.0" || body.type !== "mock-tee-attestation") {
    return { ok: false, reason: "Attestation type is not mock-tee-attestation" };
  }
  if (body.quote?.format !== "mock-v1") {
    return { ok: false, reason: "Unrecognized quote format. A real TEE replaces the checker in verifyAttestation" };
  }
  let signatureOk = false;
  try {
    const publicKey = await importEd25519Public(pin.verifyingKey);
    signatureOk = await verifyBytes(
      publicKey,
      textEncoder.encode(canonicalJson(body)),
      b64ToBytes(signature),
    );
  } catch {
    signatureOk = false;
  }
  if (!signatureOk) {
    return { ok: false, reason: "Attestation signature does not match the pinned trust root" };
  }
  if (body.verifyingKey !== pin.verifyingKey) {
    return { ok: false, reason: "Verifying key in the report does not match the pinned trust root" };
  }
  if (body.mrEnclave !== pin.mrEnclave) {
    return { ok: false, reason: "MRENCLAVE does not match the pinned measurement" };
  }
  if (body.mrSigner !== pin.mrSigner) {
    return { ok: false, reason: "MRSIGNER does not match the pinned signer" };
  }
  if (body.hardwareFingerprint !== pin.hardwareFingerprint) {
    return { ok: false, reason: "Hardware fingerprint does not match the pinned value" };
  }
  if (body.encryptionAlgorithm !== "X25519-HKDF-SHA256-AES-256-GCM") {
    return { ok: false, reason: "Unexpected encryption algorithm" };
  }
  const expectedReportData = await sha256Hex(`${body.encryptionPublicKey}|${body.mrEnclave}`);
  if (body.reportData !== expectedReportData) {
    return { ok: false, reason: "reportData is not bound to the encryption public key and measurement" };
  }
  if (body.encryptionPublicKey !== pin.encryptionPublicKey) {
    return { ok: false, reason: "Encryption public key does not match the pinned key" };
  }
  const expiresAt = Date.parse(body.expiresAt);
  const issuedAt = Date.parse(body.issuedAt);
  if (Number.isNaN(expiresAt) || expiresAt < Date.now()) {
    return { ok: false, reason: "Attestation has expired" };
  }
  if (Number.isNaN(issuedAt) || issuedAt > Date.now() + 5 * 60 * 1000) {
    return { ok: false, reason: "Attestation issue time is invalid" };
  }
  return {
    ok: true,
    publicKey: body.encryptionPublicKey,
    hardwareFingerprint: body.hardwareFingerprint,
  };
}

/**
 * Verify a zero-retention receipt. The caller passes promptSha256 and completionSha256 computed from local plaintext.
 * A mismatch means the receipt was not issued for this question and answer.
 */
export async function verifyReceipt(receipt, pin, expected) {
  if (!receipt || typeof receipt !== "object" || !receipt.body || typeof receipt.signature !== "string") {
    return { ok: false, reason: "Receipt is incomplete" };
  }
  const { body, signature } = receipt;
  let signatureOk = false;
  try {
    const publicKey = await importEd25519Public(pin.verifyingKey);
    signatureOk = await verifyBytes(
      publicKey,
      textEncoder.encode(canonicalJson(body)),
      b64ToBytes(signature),
    );
  } catch {
    signatureOk = false;
  }
  if (!signatureOk) {
    return { ok: false, reason: "Receipt signature is invalid" };
  }
  if (body.type !== "zero-retention-inference-receipt" || body.v !== 1) {
    return { ok: false, reason: "Receipt type is wrong" };
  }
  if (body.zeroRetention !== true || body.plaintextPersisted !== false) {
    return { ok: false, reason: "Receipt does not claim zero retention" };
  }
  if (body.stream !== false) {
    return { ok: false, reason: "Receipt is not stream:false" };
  }
  if (expected?.promptSha256 && body.promptSha256 !== expected.promptSha256) {
    return { ok: false, reason: "Receipt prompt digest does not match the local plaintext" };
  }
  if (expected?.completionSha256 && body.completionSha256 !== expected.completionSha256) {
    return { ok: false, reason: "Receipt answer digest does not match the decrypted text" };
  }
  return { ok: true, body };
}

/** One-way digest of a receipt. The ledger and the chain store these 32 bytes only. */
export async function receiptDigest(receipt) {
  return sha256Hex(canonicalJson({ body: receipt.body, signature: receipt.signature }));
}

/**
 * Simulated transaction hash for the offline demo.
 * The same receipt digest always yields the same 0x value, so a changed ledger is detectable. This is not a broadcast transaction.
 */
export async function simulatedTxHash(receiptSha256) {
  const digest = await sha256Hex(`pabr-sim-anchor-v1:${receiptSha256}`);
  return `0x${digest}`;
}

/**
 * Recompute the receipt digest locally and compare it with the anchor record.
 * A simulated anchor must also reproduce the transaction hash from that digest.
 */
export async function compareAnchor(receipt, record) {
  if (!record || typeof record.receiptSha256 !== "string" || typeof record.txHash !== "string") {
    return "missing";
  }
  const local = await receiptDigest(receipt);
  if (local !== record.receiptSha256) return "mismatch";
  if (record.mode === "evm") return "verified";
  const expected = await simulatedTxHash(local);
  return record.txHash === expected ? "verified" : "mismatch";
}
