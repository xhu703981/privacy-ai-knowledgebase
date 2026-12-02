"""Switch between the demo stub and a named adapter. Chutes is a separate channel."""

from __future__ import annotations

import os
import re


def mock_mode_enabled():
    raw = os.environ.get("MOCK_MODE")
    if raw is None or str(raw).strip() == "":
        return None
    return bool(re.match(r"^(1|true|yes|on)$", str(raw).strip(), re.IGNORECASE))


def resolve_inference_mode() -> dict:
    mock = mock_mode_enabled()
    provider = (os.environ.get("TEE_PROVIDER") or "mock").lower()
    if mock is True:
        return {"kind": "stub", "provider": "mock", "reason": "MOCK_MODE=true"}
    if provider == "phala-redpill":
        return {"kind": "phala", "provider": "phala-redpill"}
    if provider in {"near-ai", "near"}:
        return {"kind": "near", "provider": "near-ai"}
    if provider == "openai-compatible" or mock is False:
        return {"kind": "openai", "provider": "openai-compatible"}
    return {"kind": "stub", "provider": "mock", "reason": "TEE_PROVIDER=mock"}


def is_chutes_provider() -> bool:
    return (os.environ.get("TEE_PROVIDER") or "").strip().lower() == "chutes"


def resolve_channel() -> dict:
    if is_chutes_provider():
        return {
            "channel": "chutes",
            "provider": "chutes",
            "model": (os.environ.get("CHUTES_MODEL") or "google/gemma-4-31B-turbo-TEE").strip(),
        }
    inference = resolve_inference_mode()
    return {"channel": "enclave", "provider": inference["provider"], "model": "", "inference": inference}
