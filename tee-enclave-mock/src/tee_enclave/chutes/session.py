"""Check catalog and evidence, bind one invocation nonce, then forward ciphertext.

The browser never receives the nonce. A nonce is stored only after this process accepts the instance.
"""

from __future__ import annotations

import base64
import math
import os
import re
import time
import uuid

from .client import (
    configured_model,
    fetch_catalog,
    fetch_evidence,
    fetch_instances,
    forward_invoke,
)
from .decide import decide_instance, expected_report_data
from .key import load_chutes_key
from .verify_evidence import verify_bundle

BIND_TTL_MS = 30_000
_bindings: dict[str, dict] = {}
_NONCE = re.compile(r"^[A-Za-z0-9_-]{8,200}$")
_INSTANCE = re.compile(r"^[0-9a-fA-F-]{36}$")


def usable_invocation_nonce(value) -> bool:
    return isinstance(value, str) and bool(_NONCE.fullmatch(value))


def _binding_key(chute_id, instance_id) -> str:
    return f"{chute_id}\n{instance_id}"


def bind_verified_invocation(fields: dict, now: float | None = None) -> bool:
    now = time.time() * 1000 if now is None else now
    nonce = fields.get("nonce")
    instance_id = fields.get("instanceId")
    if not usable_invocation_nonce(nonce):
        return False
    if not isinstance(instance_id, str) or not _INSTANCE.fullmatch(instance_id):
        return False
    key = _binding_key(str(fields.get("chuteId") or ""), instance_id)
    cap = fields.get("expiresAtMs")
    try:
        cap_num = float(cap)
        cap_ok = math.isfinite(cap_num)
    except (TypeError, ValueError):
        cap_num = now + BIND_TTL_MS
        cap_ok = False
    expires_at = min(now + BIND_TTL_MS, cap_num if cap_ok else now + BIND_TTL_MS)
    current = _bindings.get(key)
    if expires_at - now < 5000:
        return bool(current and current["expiresAt"] - now >= 5000)
    if current and current["expiresAt"] > expires_at:
        return True
    _bindings[key] = {"nonce": nonce, "expiresAt": expires_at}
    return True


def claim_verified_invocation(chute_id, instance_id, now: float | None = None) -> dict:
    now = time.time() * 1000 if now is None else now
    key = _binding_key(str(chute_id or ""), str(instance_id or ""))
    row = _bindings.get(key)
    if not row:
        return {"ok": False, "reason": "missing"}
    del _bindings[key]
    if row["expiresAt"] <= now:
        return {"ok": False, "reason": "expired"}
    return {"ok": True, "nonce": row["nonce"]}


def _public_body(extra: dict) -> dict:
    body = {
        "provider": "chutes",
        "stream": False,
        "verified": False,
        "model": configured_model(),
        "chuteId": "",
        "confidentialCompute": False,
        "attestationNonce": extra.get("attestationNonce") or "",
        "keyConfigured": bool(load_chutes_key()),
        "instances": [],
    }
    body.update(extra)
    return body


def _tri_bool(value):
    if value is True:
        return True
    if value is False:
        return False
    return None


def verify_chutes_channel(attestation_nonce, exclude_instance_ids=None) -> dict:
    exclude = {item for item in (exclude_instance_ids or []) if isinstance(item, str)}
    if not re.fullmatch(r"[0-9a-f]{64}", str(attestation_nonce or "")):
        return {"http": 400, "body": _public_body({"reason": "bad-nonce", "attestationNonce": ""})}
    model_name = configured_model()
    catalog = fetch_catalog(model_name)
    if not catalog["ok"]:
        return {"http": 200, "body": _public_body({"reason": catalog["reason"], "attestationNonce": attestation_nonce, "model": model_name})}
    if catalog["confidentialCompute"] is not True or not catalog["chuteId"]:
        reason = "chute-id-missing" if catalog["confidentialCompute"] is True else "confidential-compute-false"
        return {
            "http": 200,
            "body": _public_body(
                {
                    "reason": reason,
                    "attestationNonce": attestation_nonce,
                    "model": catalog["model"],
                    "chuteId": catalog["chuteId"] or "",
                    "confidentialCompute": False,
                }
            ),
        }
    pinned = str(os.environ.get("CHUTES_CHUTE_ID") or "").strip()
    if pinned and pinned != catalog["chuteId"]:
        return {
            "http": 200,
            "body": _public_body(
                {
                    "reason": "chute-id-mismatch",
                    "attestationNonce": attestation_nonce,
                    "model": catalog["model"],
                    "chuteId": catalog["chuteId"],
                    "confidentialCompute": True,
                }
            ),
        }
    key = load_chutes_key()
    if not key:
        return {
            "http": 200,
            "body": _public_body(
                {
                    "reason": "key-missing",
                    "attestationNonce": attestation_nonce,
                    "model": catalog["model"],
                    "chuteId": catalog["chuteId"],
                    "confidentialCompute": True,
                    "keyConfigured": False,
                }
            ),
        }

    evidence_started = time.time() * 1000
    evidence = fetch_evidence(catalog["chuteId"], attestation_nonce, key)
    evidence_ms = int(time.time() * 1000 - evidence_started)
    if not evidence["ok"]:
        print(f"[TEE][CHUTES] Evidence fetch failed status={evidence.get('status') or '-'}", flush=True)
        return {
            "http": 200,
            "body": _public_body(
                {
                    "reason": evidence["reason"],
                    "attestationNonce": attestation_nonce,
                    "model": catalog["model"],
                    "chuteId": catalog["chuteId"],
                    "confidentialCompute": True,
                }
            ),
        }
    discovery_started = time.time() * 1000
    discovery = fetch_instances(catalog["chuteId"], key)
    discovery_ms = int(time.time() * 1000 - discovery_started)
    if not discovery["ok"]:
        print(f"[TEE][CHUTES] Instance discovery failed status={discovery.get('status') or '-'}", flush=True)
        return {
            "http": 200,
            "body": _public_body(
                {
                    "reason": discovery["reason"],
                    "attestationNonce": attestation_nonce,
                    "model": catalog["model"],
                    "chuteId": catalog["chuteId"],
                    "confidentialCompute": True,
                }
            ),
        }

    failed = set(evidence["failedInstanceIds"])
    evidence_by_id = {}
    for item in evidence["evidence"]:
        if isinstance(item, dict) and isinstance(item.get("instance_id"), str):
            evidence_by_id[item["instance_id"]] = item
    instances = []
    attest_started = time.time() * 1000
    checked_count = 0
    bound = False
    for inst in discovery["instances"][:16]:
        if inst["instanceId"] in exclude:
            continue
        if inst["instanceId"] in failed:
            instances.append(
                {
                    "instanceId": inst["instanceId"],
                    "inFailedList": True,
                    "e2ePubkeyB64": "",
                    "quoteB64": "",
                    "dcapRan": False,
                    "dcapStatus": "not-run",
                    "debugDisabled": None,
                    "gpuRan": False,
                    "gpuOk": False,
                    "rsa": "absent",
                    "mrtd": "",
                    "reportDataHex": "",
                    "bindingMatch": False,
                    "accepted": False,
                    "reasons": ["in-failed-list"],
                }
            )
            continue
        invocation_nonce = next((item for item in inst.get("nonces") or [] if usable_invocation_nonce(item)), "")
        if not invocation_nonce:
            continue
        checked_count += 1
        item = evidence_by_id.get(inst["instanceId"]) or {}
        quote_b64 = item.get("quote") if isinstance(item.get("quote"), str) else ""
        try:
            quote_bytes = base64.b64decode(quote_b64, validate=False) if quote_b64 else b""
        except Exception:
            quote_bytes = b""
        expected = expected_report_data(attestation_nonce, inst["e2ePubkeyB64"])
        checked = verify_bundle(
            {
                "quote_b64": quote_b64,
                "gpu_evidence": item.get("gpu_evidence") if isinstance(item.get("gpu_evidence"), list) else [],
                "certificate_b64": item.get("certificate") if isinstance(item.get("certificate"), str) else "",
                "signature_b64": item.get("signature") if isinstance(item.get("signature"), str) else "",
                "attested_body_b64": item.get("attested_body") if isinstance(item.get("attested_body"), str) else "",
                "expected_report_data": expected,
            }
        )
        decision = decide_instance(
            {
                "confidentialCompute": True,
                "inFailedList": False,
                "attestationNonce": attestation_nonce,
                "e2ePubkeyB64": inst["e2ePubkeyB64"],
                "quoteBytes": quote_bytes,
                "dcapRan": checked.get("dcapRan") is True,
                "dcapStatus": checked.get("dcapStatus") if isinstance(checked.get("dcapStatus"), str) else "not-run",
                "debugDisabled": _tri_bool(checked.get("debugDisabled")),
                "gpuRan": checked.get("gpuRan") is True,
                "gpuOk": checked.get("gpuOk") is True,
                "rsa": checked.get("rsa") if checked.get("rsa") in {"passed", "failed"} else "absent",
            }
        )
        reasons = list(decision["reasons"])
        if (
            checked.get("reportDataFromQuote")
            and decision["reportDataHex"]
            and checked.get("reportDataFromQuote") != decision["reportDataHex"]
        ):
            reasons.append("verifier-disagreement")
        passed = decision["accepted"] and "verifier-disagreement" not in reasons
        if passed:
            bound = bind_verified_invocation(
                {
                    "chuteId": catalog["chuteId"],
                    "instanceId": inst["instanceId"],
                    "nonce": invocation_nonce,
                    "expiresAtMs": discovery["expiresAtMs"],
                }
            )
            if not bound:
                reasons.append("nonce-window-closed")
        instances.append(
            {
                "instanceId": inst["instanceId"],
                "inFailedList": False,
                "e2ePubkeyB64": inst["e2ePubkeyB64"],
                "quoteB64": quote_b64,
                "dcapRan": checked.get("dcapRan") is True,
                "dcapStatus": checked.get("dcapStatus") if isinstance(checked.get("dcapStatus"), str) else "not-run",
                "debugDisabled": _tri_bool(checked.get("debugDisabled")),
                "gpuRan": checked.get("gpuRan") is True,
                "gpuOk": checked.get("gpuOk") is True,
                "rsa": checked.get("rsa") if checked.get("rsa") in {"passed", "failed"} else "absent",
                "mrtd": checked.get("mrtd") if isinstance(checked.get("mrtd"), str) else "",
                "reportDataHex": decision["reportDataHex"],
                "bindingMatch": decision["bindingMatch"],
                "accepted": bool(passed and bound),
                "reasons": reasons,
            }
        )
        if passed:
            break
    attest_ms = int(time.time() * 1000 - attest_started)
    accepted = len([item for item in instances if item["accepted"]])
    for item in instances:
        if item["accepted"] and item["instanceId"]:
            print(f"[TEE][CHUTES] accepted-instance {item['instanceId']}", flush=True)
    print(
        f"[TEE][CHUTES] verify-timing evidence_ms={evidence_ms} discovery_ms={discovery_ms} "
        f"attest_ms={attest_ms} checked={checked_count} bound={1 if bound else 0}",
        flush=True,
    )
    print(
        f"[TEE][CHUTES] verify model={catalog['model']} chute={catalog['chuteId']} "
        f"discovered={len(discovery['instances'])} failedList={len(failed)} accepted={accepted} "
        "key not logged, user content not decrypted",
        flush=True,
    )
    return {
        "http": 200,
        "body": _public_body(
            {
                "reason": "ok" if accepted else ("no-verified-instance" if instances else "no-instance"),
                "verified": accepted > 0,
                "attestationNonce": attestation_nonce,
                "model": catalog["model"],
                "chuteId": catalog["chuteId"],
                "confidentialCompute": True,
                "keyConfigured": True,
                "instances": instances,
            }
        ),
    }


def invoke_chutes_ciphertext(body: dict) -> dict:
    if not load_chutes_key():
        return {"http": 503, "body": {"error": "key-missing"}}
    chute_id = str(body.get("chuteId") or "")
    instance_id = str(body.get("instanceId") or "")
    ciphertext_b64 = str(body.get("ciphertext") or "")
    if body.get("stream") is not False or body.get("e2ePath") != "/v1/chat/completions":
        return {"http": 400, "body": {"error": "bad_envelope"}}
    try:
        ciphertext = base64.b64decode(ciphertext_b64, validate=False)
    except Exception:
        return {"http": 400, "body": {"error": "bad_ciphertext"}}
    if len(ciphertext) < 1116:
        return {"http": 400, "body": {"error": "bad_ciphertext"}}
    if _INSTANCE.fullmatch(instance_id):
        print(f"[TEE][CHUTES] attempt instance={instance_id}", flush=True)
    claimed = claim_verified_invocation(chute_id, instance_id)
    if not claimed["ok"]:
        if _INSTANCE.fullmatch(instance_id):
            print(f"[TEE][CHUTES] attempt instance={instance_id} result=unavailable", flush=True)
        error = "nonce_expired" if claimed["reason"] == "expired" else "instance_unavailable"
        return {"http": 409, "body": {"error": error}}
    forwarded = forward_invoke(chute_id, instance_id, claimed["nonce"], ciphertext)
    if not forwarded["ok"]:
        status = forwarded.get("status") or 502
        if status in {403, 409}:
            if _INSTANCE.fullmatch(instance_id):
                print(f"[TEE][CHUTES] attempt instance={instance_id} result=unavailable", flush=True)
            return {"http": 409, "body": {"error": "nonce_expired" if status == 403 else "instance_unavailable"}}
        return {"http": status, "body": {"error": forwarded.get("reason") or "chutes_invoke_failed"}}
    forward_id = str(uuid.uuid4())
    print(
        f"[TEE][CHUTES] forward instance={instance_id} bytes={len(ciphertext)} "
        f"responseBytes={len(forwarded['ciphertext'])} request body not decrypted",
        flush=True,
    )
    return {
        "http": 200,
        "body": {
            "stream": False,
            "provider": "chutes",
            "encrypted": True,
            "instanceId": instance_id,
            "chuteId": chute_id,
            "ciphertext": base64.b64encode(forwarded["ciphertext"]).decode("ascii"),
            "forwardId": forward_id,
        },
    }
