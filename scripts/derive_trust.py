"""Write the public pin files from the Python enclave key derivation.

Writes public keys and measurements only. Does not write a private key.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEE_SRC = ROOT / "tee-enclave-mock" / "src"
sys.path.insert(0, str(TEE_SRC))

from tee_enclave.keys import public_material  # noqa: E402

NOTE = (
    "Public keys and measurements only. The browser uses this file to verify "
    "enclave attestation. After changing TEE_KEY_SEED, regenerate this file and rebuild the frontend."
)


def main() -> int:
    seed = os.environ.get("TEE_KEY_SEED") or "privacy-ai-blind-router-demo-v1"
    material = public_material(seed)
    pin = {
        "seedId": material["seedId"],
        "note": NOTE,
        "encryptionAlgorithm": "X25519-HKDF-SHA256-AES-256-GCM",
        "encryptionPublicKey": material["encryptionPublicKey"],
        "verifyingKey": material["verifyingKey"],
        "mrEnclave": material["mrEnclave"],
        "mrSigner": material["mrSigner"],
        "hardwareFingerprint": material["hardwareFingerprint"],
        "measurementDescriptor": material["measurementDescriptor"],
        "signerDescriptor": material["signerDescriptor"],
    }
    targets = [
        ROOT / "trust" / "pinned-public.json",
        ROOT / "frontend" / "public" / "pinned-trust.json",
        ROOT / "frontend" / "src" / "trust" / "pinned-trust.json",
    ]
    body = json.dumps(pin, indent=2) + "\n"
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        print(f"wrote {target.relative_to(ROOT)}")
    print(f"encryptionPublicKey {pin['encryptionPublicKey']}")
    print(f"verifyingKey        {pin['verifyingKey']}")
    print(f"hardwareFingerprint {pin['hardwareFingerprint']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
