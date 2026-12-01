/**
 * Chutes E2EE envelope: ML-KEM-768 + HKDF-SHA256 + gzip + ChaCha20-Poly1305.
 *
 * Aligned with the official chutes-e2ee-transport crypto.py:
 *   salt = first 16 bytes of mlkem_ct
 *   info = "e2e-req-v1" / "e2e-resp-v1"
 *   blob = mlkem_ct(1088) + nonce(12) + ciphertext + tag(16)
 *   The request JSON carries e2e_response_pk so the instance can seal the answer.
 *
 * This file only encrypts and decrypts. It does not discover instances and it does not accept an unproven public key.
 * The blind router and the port 8641 forward path must not import it. User plaintext is opened only in the browser.
 * v1 is a whole payload and stream must be false. Streaming uses a different info label and is not implemented here.
 */
import { chacha20poly1305 } from "@noble/ciphers/chacha.js";
import { ml_kem768 } from "@noble/post-quantum/ml-kem.js";
import { b64ToBytes, bytesToB64 } from "./protocol.js";

const MLKEM_CT = 1088;
const NONCE_LEN = 12;
const TAG_LEN = 16;
const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder();
const INFO_REQ = textEncoder.encode("e2e-req-v1");
const INFO_RESP = textEncoder.encode("e2e-resp-v1");

function concat(parts) {
  const out = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

async function gzipBytes(bytes) {
  const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

async function gunzipBytes(bytes) {
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

async function deriveKey(sharedSecret, mlkemCt, info) {
  const key = await crypto.subtle.importKey("raw", sharedSecret, "HKDF", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: mlkemCt.slice(0, 16), info },
    key,
    256,
  );
  return new Uint8Array(bits);
}

function chachaEncrypt(keyBytes, nonce, plaintext) {
  // Additional data is empty, matching aad=None in the official client. The browser and Node use this same implementation.
  return chacha20poly1305(keyBytes, nonce).encrypt(plaintext);
}

function chachaDecrypt(keyBytes, nonce, ciphertextAndTag) {
  return chacha20poly1305(keyBytes, nonce).decrypt(ciphertextAndTag);
}

function splitBlob(blob) {
  if (!(blob instanceof Uint8Array) || blob.length < MLKEM_CT + NONCE_LEN + TAG_LEN) {
    throw new Error("short-blob");
  }
  return {
    mlkemCt: blob.slice(0, MLKEM_CT),
    nonce: blob.slice(MLKEM_CT, MLKEM_CT + NONCE_LEN),
    packed: blob.slice(MLKEM_CT + NONCE_LEN),
  };
}

export async function buildE2eeRequest(e2ePubkeyB64, payload) {
  if (!payload || payload.stream !== false) {
    throw new Error("stream-must-be-false");
  }
  const peer = b64ToBytes(e2ePubkeyB64);
  if (peer.length !== ml_kem768.lengths.publicKey) throw new Error("bad-e2e-pubkey");
  const responseKeys = ml_kem768.keygen();
  const encapsulated = ml_kem768.encapsulate(peer);
  const symKey = await deriveKey(encapsulated.sharedSecret, encapsulated.cipherText, INFO_REQ);
  const payloadWithKey = {
    ...payload,
    e2e_response_pk: bytesToB64(responseKeys.publicKey),
  };
  const compressed = await gzipBytes(textEncoder.encode(JSON.stringify(payloadWithKey)));
  const nonce = crypto.getRandomValues(new Uint8Array(NONCE_LEN));
  const packed = chachaEncrypt(symKey, nonce, compressed);
  return {
    blob: concat([encapsulated.cipherText, nonce, packed]),
    responseSecretKey: responseKeys.secretKey,
  };
}

export async function openE2eeRequest(blob, instanceSecretKey) {
  const parts = splitBlob(blob);
  const shared = ml_kem768.decapsulate(parts.mlkemCt, instanceSecretKey);
  const symKey = await deriveKey(shared, parts.mlkemCt, INFO_REQ);
  const compressed = chachaDecrypt(symKey, parts.nonce, parts.packed);
  return JSON.parse(textDecoder.decode(await gunzipBytes(compressed)));
}

export async function buildE2eeResponse(responsePkB64, payload) {
  const peer = b64ToBytes(responsePkB64);
  const encapsulated = ml_kem768.encapsulate(peer);
  const symKey = await deriveKey(encapsulated.sharedSecret, encapsulated.cipherText, INFO_RESP);
  const compressed = await gzipBytes(textEncoder.encode(JSON.stringify(payload)));
  const nonce = crypto.getRandomValues(new Uint8Array(NONCE_LEN));
  const packed = chachaEncrypt(symKey, nonce, compressed);
  return concat([encapsulated.cipherText, nonce, packed]);
}

export async function decryptE2eeResponse(blob, responseSecretKey) {
  const parts = splitBlob(blob);
  const shared = ml_kem768.decapsulate(parts.mlkemCt, responseSecretKey);
  const symKey = await deriveKey(shared, parts.mlkemCt, INFO_RESP);
  const compressed = chachaDecrypt(symKey, parts.nonce, parts.packed);
  return JSON.parse(textDecoder.decode(await gunzipBytes(compressed)));
}

export function e2eeCompletionText(payload) {
  if (!payload || typeof payload !== "object") return "";
  if (typeof payload.content === "string") return payload.content;
  const choice = Array.isArray(payload.choices) ? payload.choices[0] : null;
  const content = choice?.message?.content ?? choice?.text;
  return typeof content === "string" ? content : "";
}
