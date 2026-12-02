"""Fail-closed decision for one Chutes instance. A well-formed bundle is not a pass."""

from __future__ import annotations

import base64
import hashlib
import re

MLKEM768_PUBLIC_BYTES = 1184


def expected_report_data(attestation_nonce: str, e2e_pubkey_b64: str) -> str:
    return hashlib.sha256(f"{attestation_nonce}{e2e_pubkey_b64}".encode("utf-8")).hexdigest()


def extract_report_data_hex(quote: bytes) -> str:
    if len(quote) < 632:
        return ""
    return quote[48 + 520 : 48 + 584].hex()[:64]


def _push(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def decide_instance(payload: dict) -> dict:
    reasons: list[str] = []
    nonce = str(payload.get("attestationNonce") or "")
    pubkey = str(payload.get("e2ePubkeyB64") or "")
    if payload.get("confidentialCompute") is not True:
        _push(reasons, "confidential-compute-false")
    if payload.get("inFailedList") is True:
        _push(reasons, "in-failed-list")
    if not re.fullmatch(r"[0-9a-f]{64}", nonce):
        _push(reasons, "bad-nonce")
    pubkey_bytes = None
    if pubkey:
        try:
            pubkey_bytes = base64.b64decode(pubkey, validate=False)
        except Exception:
            pubkey_bytes = None
    if not pubkey_bytes or len(pubkey_bytes) != MLKEM768_PUBLIC_BYTES:
        _push(reasons, "bad-pubkey")
    quote = payload.get("quoteBytes") if isinstance(payload.get("quoteBytes"), (bytes, bytearray)) else b""
    report_hex = extract_report_data_hex(bytes(quote)) if len(quote) >= 632 else ""
    if len(quote) < 632:
        _push(reasons, "quote-too-short")
    expected = "" if "bad-nonce" in reasons or "bad-pubkey" in reasons else expected_report_data(nonce, pubkey)
    binding_match = bool(expected) and report_hex == expected
    if not binding_match:
        _push(reasons, "report-data-mismatch")
    if payload.get("dcapRan") is not True:
        _push(reasons, "dcap-not-run")
    elif payload.get("dcapStatus") != "UpToDate":
        _push(reasons, "dcap-status")
    debug = payload.get("debugDisabled")
    if debug is not True:
        _push(reasons, "debug-enabled" if debug is False else "debug-unknown")
    if payload.get("gpuRan") is not True:
        _push(reasons, "gpu-not-run")
    elif payload.get("gpuOk") is not True:
        _push(reasons, "gpu-failed")
    rsa = payload.get("rsa")
    if rsa == "passed":
        pass
    elif rsa == "failed":
        _push(reasons, "rsa-failed")
    else:
        _push(reasons, "rsa-absent")
    return {
        "accepted": len(reasons) == 0,
        "reasons": reasons,
        "reportDataHex": report_hex,
        "expectedReportData": expected,
        "bindingMatch": binding_match,
    }
