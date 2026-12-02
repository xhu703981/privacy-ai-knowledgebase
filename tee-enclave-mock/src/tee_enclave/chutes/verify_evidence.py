#!/usr/bin/env python3
"""Run Intel DCAP, NVIDIA GPU attestation, and the RSA possession check on one Chutes evidence bundle.

A missing library, missing material, or a library error is a failure. A check that did not run is not a pass.
This process does not receive a Chutes API key and does not receive the user question.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import tempfile


def extract_report_data(quote: bytes) -> str:
    if len(quote) < 632:
        return ""
    td_report = quote[48:632]
    return td_report[520:584].hex().lower()[:64]


def empty_result() -> dict:
    return {
        "dcapRan": False,
        "dcapStatus": "not-run",
        "debugDisabled": None,
        "mrtd": "",
        "reportDataFromQuote": "",
        "bindingMatch": False,
        "gpuRan": False,
        "gpuOk": False,
        "rsa": "absent",
        "error": "",
    }


def load_quote(quote_b64: str) -> bytes:
    if not quote_b64:
        return b""
    try:
        return base64.b64decode(quote_b64, validate=False)
    except Exception:
        return b""


def verify_dcap(result: dict, quote: bytes) -> None:
    if not quote:
        result["dcapStatus"] = "no-quote"
        return
    try:
        from dcap_qvl import get_collateral_and_verify
    except ImportError:
        result["dcapStatus"] = "not-installed"
        return

    result["dcapRan"] = True
    try:
        import asyncio

        verified = asyncio.run(get_collateral_and_verify(quote))
        if hasattr(verified, "to_json"):
            report = json.loads(verified.to_json())
        elif isinstance(verified, str):
            report = json.loads(verified)
        elif isinstance(verified, dict):
            report = verified
        else:
            report = json.loads(str(verified))
        status = str(report.get("status") or "Unknown")
        result["dcapStatus"] = status
        td_report = (report.get("report") or {}).get("TD10") or {}
        attributes = str(td_report.get("td_attributes") or "")
        if attributes:
            value = int.from_bytes(bytes.fromhex(attributes), byteorder="little")
            result["debugDisabled"] = not bool(value & 1)
        mrtd = td_report.get("mr_td") or td_report.get("mrtd") or ""
        result["mrtd"] = str(mrtd)
    except Exception as exc:
        result["dcapStatus"] = "error"
        message = str(exc).splitlines()[0][:180]
        result["error"] = f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def verify_gpu(result: dict, gpu_evidence, expected: str) -> None:
    if not gpu_evidence:
        result["gpuRan"] = False
        result["gpuOk"] = False
        return
    held_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        try:
            from nv_attestation_sdk.attestation import Attestation, Devices, Environment
        except ImportError:
            result["gpuRan"] = False
            result["gpuOk"] = False
            result["error"] = ",".join(part for part in (result["error"], "gpu-sdk-missing") if part)
            return
        result["gpuRan"] = True
        try:
            client = Attestation()
            client.add_verifier(Devices.GPU, Environment.REMOTE, "", "")
            client.set_nonce(expected)
            result["gpuOk"] = bool(client.attest(gpu_evidence))
        except Exception as exc:
            result["gpuOk"] = False
            result["error"] = ",".join(part for part in (result["error"], type(exc).__name__) if part)
    finally:
        sys.stdout = held_stdout


def verify_rsa(result: dict, payload: dict) -> None:
    signature = payload.get("signature_b64") or ""
    attested_body = payload.get("attested_body_b64") or ""
    certificate = payload.get("certificate_b64") or ""
    if not signature or not attested_body:
        result["rsa"] = "absent"
        return
    try:
        from cryptography import x509
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        result["rsa"] = "failed"
        result["error"] = ",".join(part for part in (result["error"], "cryptography-missing") if part)
        return
    try:
        if not certificate:
            raise ValueError("no-cert")
        cert = x509.load_der_x509_certificate(base64.b64decode(certificate))
        cert.public_key().verify(
            base64.b64decode(signature),
            base64.b64decode(attested_body),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        result["rsa"] = "passed"
    except InvalidSignature:
        result["rsa"] = "failed"
    except Exception:
        result["rsa"] = "failed"


def verify_bundle(payload: dict) -> dict:
    """Same checks as the CLI. Returns a dict. Does not print the bundle."""
    result = empty_result()
    quote = load_quote(str(payload.get("quote_b64") or ""))
    extracted = extract_report_data(quote)
    expected = str(payload.get("expected_report_data") or "").lower()
    result["reportDataFromQuote"] = extracted
    result["bindingMatch"] = bool(expected) and extracted == expected
    held_stdout = sys.stdout
    sys.stdout = sys.stderr
    previous = os.getcwd()
    work = tempfile.mkdtemp(prefix="pabr-verify-")
    os.chdir(work)
    try:
        verify_dcap(result, quote)
        verify_gpu(result, payload.get("gpu_evidence") or [], expected)
        verify_rsa(result, payload)
    finally:
        sys.stdout = held_stdout
        os.chdir(previous)
        shutil.rmtree(work, ignore_errors=True)
    return result


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        sys.stdout.write(json.dumps({"ok": False, "error": "bad-input"}))
        return
    if not isinstance(payload, dict):
        sys.stdout.write(json.dumps({"ok": False, "error": "bad-input"}))
        return
    sys.stdout.write(json.dumps(verify_bundle(payload)))


if __name__ == "__main__":
    main()
