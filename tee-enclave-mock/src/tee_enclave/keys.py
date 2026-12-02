"""Demo key derivation.

The private key is not written to disk. SHA-256(TEE_KEY_SEED) then SHA-256(seed || label)
rebuilds the same X25519 and Ed25519 pairs the browser has pinned.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

MEASUREMENT = "privacy-ai-blind-router/tee-enclave-mock/v1"
SIGNER = "privacy-ai-blind-router/mock-vendor-signer/v1"
DEFAULT_SEED = "privacy-ai-blind-router-demo-v1"


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def derive_material(seed_string: str = DEFAULT_SEED) -> dict:
    seed = _sha256(seed_string.encode("utf-8"))
    x_seed = _sha256(seed + b"x25519-enc-v1")
    ed_seed = _sha256(seed + b"ed25519-sign-v1")
    x_private = X25519PrivateKey.from_private_bytes(x_seed)
    ed_private = Ed25519PrivateKey.from_private_bytes(ed_seed)
    encryption_public = base64.b64encode(x_private.public_key().public_bytes_raw()).decode("ascii")
    verifying = base64.b64encode(ed_private.public_key().public_bytes_raw()).decode("ascii")
    mr_enclave = hashlib.sha256(MEASUREMENT.encode("utf-8")).hexdigest()
    mr_signer = hashlib.sha256(SIGNER.encode("utf-8")).hexdigest()
    fingerprint = hashlib.sha256(f"{mr_enclave}|{mr_signer}|MOCK_TDX".encode("utf-8")).hexdigest()
    return {
        "seedId": seed_string,
        "x_private": x_private,
        "ed_private": ed_private,
        "encryptionPublicKey": encryption_public,
        "verifyingKey": verifying,
        "mrEnclave": mr_enclave,
        "mrSigner": mr_signer,
        "hardwareFingerprint": fingerprint,
        "measurementDescriptor": MEASUREMENT,
        "signerDescriptor": SIGNER,
    }


def load_keys() -> dict:
    return derive_material(os.environ.get("TEE_KEY_SEED") or DEFAULT_SEED)


def public_material(seed_string: str | None = None) -> dict:
    material = derive_material(seed_string or os.environ.get("TEE_KEY_SEED") or DEFAULT_SEED)
    return {key: value for key, value in material.items() if key not in {"x_private", "ed_private"}}


if __name__ == "__main__":
    json.dump(public_material(), sys.stdout)
    sys.stdout.write("\n")
