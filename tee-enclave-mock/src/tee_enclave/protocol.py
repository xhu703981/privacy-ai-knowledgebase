"""X25519, HKDF-SHA256, and AES-256-GCM matching the browser Web Crypto path.

The browser still uses shared/protocol.js. These functions reproduce those bytes:
salt pabr-v1, info pabr-request-v1 or pabr-response-v1, and the ephemeral public key as additional data.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

REQUEST_INFO = b"pabr-request-v1"
RESPONSE_INFO = b"pabr-response-v1"
HKDF_SALT = b"pabr-v1"


def canonical_json(value) -> str:
    if value is None or not isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    keys = sorted(value.keys())
    return "{" + ",".join(json.dumps(key, ensure_ascii=False) + ":" + canonical_json(value[key]) for key in keys) + "}"


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64_bytes(text: str) -> bytes:
    return base64.b64decode(text, validate=False)


def derive_key(shared: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=HKDF_SALT, info=info).derive(shared)


def generate_ephemeral() -> tuple[X25519PrivateKey, bytes]:
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    return private, public


def seal(my_private: X25519PrivateKey, their_public_raw: bytes, payload, aad: bytes, info: bytes) -> dict:
    shared = my_private.exchange(X25519PublicKey.from_public_bytes(their_public_raw))
    key = derive_key(shared, info)
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, canonical_json(payload).encode("utf-8"), aad)
    return {"nonce": b64(nonce), "ciphertext": b64(ciphertext)}


def open_seal(my_private: X25519PrivateKey, their_public_raw: bytes, nonce_b64: str, ciphertext_b64: str, aad: bytes, info: bytes):
    shared = my_private.exchange(X25519PublicKey.from_public_bytes(their_public_raw))
    key = derive_key(shared, info)
    plain = AESGCM(key).decrypt(b64_bytes(nonce_b64), b64_bytes(ciphertext_b64), aad)
    return json.loads(plain.decode("utf-8"))


def sign_body(private: Ed25519PrivateKey, body: dict) -> str:
    signature = private.sign(canonical_json(body).encode("utf-8"))
    return b64(signature)
