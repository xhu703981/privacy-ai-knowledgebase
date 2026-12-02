"""Remote attestation is extra status. It does not replace quote.format mock-v1 or the pinned encryption key."""

from __future__ import annotations

import json
import os
import secrets
import sys
import urllib.error
import urllib.request

from .mode import mock_mode_enabled


def remote_attestation_target():
    if mock_mode_enabled() is True:
        return None
    if os.environ.get("ATTESTATION_URL"):
        return {
            "url": os.environ["ATTESTATION_URL"],
            "key": os.environ.get("ATTESTATION_API_KEY") or os.environ.get("PHALA_API_KEY") or os.environ.get("NEAR_AI_API_KEY") or "",
            "source": "configured",
        }
    provider = (os.environ.get("TEE_PROVIDER") or "").lower()
    if provider == "phala-redpill" and os.environ.get("PHALA_API_KEY"):
        base = (os.environ.get("PHALA_BASE_URL") or "https://api.redpill.ai/v1").rstrip("/")
        return {
            "url": os.environ.get("PHALA_ATTESTATION_URL") or f"{base}/aci/attestation",
            "key": os.environ["PHALA_API_KEY"],
            "source": "phala-redpill",
        }
    if provider in {"near-ai", "near"} and os.environ.get("NEAR_ATTESTATION_URL") and os.environ.get("NEAR_AI_API_KEY"):
        return {
            "url": os.environ["NEAR_ATTESTATION_URL"],
            "key": os.environ["NEAR_AI_API_KEY"],
            "source": "near-ai",
        }
    return None


def fetch_remote_attestation() -> dict:
    target = remote_attestation_target()
    if not target:
        return {"status": "not-configured", "source": "mock-v1"}
    nonce = secrets.token_hex(32)
    url = target["url"]
    if "nonce=" not in url:
        url = f"{url}{'&' if '?' in url else '?'}nonce={nonce}"
    headers = {"Accept": "application/json"}
    if target["key"]:
        headers["Authorization"] = f"Bearer {target['key']}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            if response.status >= 400:
                print(
                    f"[TEE][ATTESTATION] Remote attestation returned HTTP {response.status}. Fell back to mock-v1. The response body was not logged.",
                    file=sys.stderr,
            flush=True,
                )
                return {"status": "fallback", "source": "mock-v1", "reason": "remote-http"}
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        print(
            f"[TEE][ATTESTATION] Remote attestation returned HTTP {exc.code}. Fell back to mock-v1. The response body was not logged.",
            file=sys.stderr,
            flush=True,
        )
        return {"status": "fallback", "source": "mock-v1", "reason": "remote-http"}
    except (urllib.error.URLError, TimeoutError):
        print("[TEE][ATTESTATION] Remote attestation is unavailable. Fell back to mock-v1.", file=sys.stderr, flush=True)
        return {"status": "fallback", "source": "mock-v1", "reason": "remote-unavailable"}
    if status >= 400:
        return {"status": "fallback", "source": "mock-v1", "reason": "remote-http"}
    try:
        report = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        print("[TEE][ATTESTATION] Remote attestation is unavailable. Fell back to mock-v1.", file=sys.stderr, flush=True)
        return {"status": "fallback", "source": "mock-v1", "reason": "remote-unavailable"}
    digest = report.get("workload_keyset_digest") if isinstance(report, dict) else ""
    digest = digest[:128] if isinstance(digest, str) else ""
    attestation = report.get("attestation") if isinstance(report, dict) else None
    tee_type = ""
    if isinstance(attestation, dict) and attestation.get("tee_type"):
        tee_type = str(attestation.get("tee_type"))
    elif isinstance(report, dict) and report.get("tee_type"):
        tee_type = str(report.get("tee_type"))
    else:
        tee_type = "remote"
    tee_type = tee_type[:64]
    print(
        f"[TEE][ATTESTATION] Fetched a remote report source={target['source']} tee={tee_type}. "
        "The encryption channel still uses the demo enclave key. The remote report is not the verification root.",
        file=sys.stderr,
        flush=True,
    )
    return {"status": "fetched", "source": target["source"], "teeType": tee_type, "digest": digest, "nonce": nonce}
