"""Read the Chutes catalog, instances, and evidence. Logs record status codes only."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .key import load_chutes_key


def _api_base() -> str:
    return (os.environ.get("CHUTES_API_BASE") or "https://api.chutes.ai").rstrip("/")


def _models_base() -> str:
    return (os.environ.get("CHUTES_MODELS_BASE") or "https://llm.chutes.ai").rstrip("/")


def configured_model() -> str:
    return (os.environ.get("CHUTES_MODEL") or "google/gemma-4-31B-turbo-TEE").strip()


def _read_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _get(url: str, headers: dict, timeout: float):
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        exc.read()
        return exc.code, b""
    except (urllib.error.URLError, TimeoutError):
        return None, b""


def fetch_catalog(model_name: str) -> dict:
    status, raw = _get(f"{_models_base()}/v1/models", {"Accept": "application/json"}, 20)
    if status is None:
        return {"ok": False, "reason": "catalog-unavailable"}
    if status >= 400:
        return {"ok": False, "reason": "catalog-unavailable", "status": status}
    body = _read_json(raw)
    rows = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), list) else []
    model = next((row for row in rows if isinstance(row, dict) and row.get("id") == model_name), None)
    if not model:
        return {"ok": False, "reason": "model-not-in-catalog"}
    chute_id = model.get("chute_id") if isinstance(model.get("chute_id"), str) else ""
    return {
        "ok": True,
        "model": model.get("id"),
        "chuteId": chute_id,
        "confidentialCompute": model.get("confidential_compute") is True,
    }


def fetch_instances(chute_id: str, key: str) -> dict:
    status, raw = _get(
        f"{_api_base()}/e2e/instances/{urllib.parse.quote(chute_id, safe='')}",
        {"Authorization": f"Bearer {key}", "Accept": "application/json"},
        30,
    )
    if status is None:
        return {"ok": False, "reason": "discovery-unavailable"}
    if status >= 400:
        return {"ok": False, "reason": "discovery-unavailable", "status": status}
    body = _read_json(raw) or {}
    instances = body.get("instances") if isinstance(body.get("instances"), list) else []
    expires_at_sec = body.get("nonce_expires_at")
    expires_in_sec = body.get("nonce_expires_in")
    try:
        expires_at_num = float(expires_at_sec)
    except (TypeError, ValueError):
        expires_at_num = 0
    try:
        expires_in_num = float(expires_in_sec)
    except (TypeError, ValueError):
        expires_in_num = 0
    if expires_at_num > 0:
        expires_at_ms = expires_at_num * 1000
    else:
        window = expires_in_num if expires_in_num > 0 else 60
        expires_at_ms = time.time() * 1000 + window * 1000
    cleaned = []
    for item in instances:
        if not isinstance(item, dict):
            continue
        if not isinstance(item.get("instance_id"), str) or not isinstance(item.get("e2e_pubkey"), str):
            continue
        nonces = item.get("nonces") if isinstance(item.get("nonces"), list) else []
        cleaned.append(
            {
                "instanceId": item["instance_id"],
                "e2ePubkeyB64": item["e2e_pubkey"],
                "nonces": [nonce for nonce in nonces if isinstance(nonce, str)],
            }
        )
    return {"ok": True, "expiresAtMs": expires_at_ms, "instances": cleaned}


def fetch_evidence(chute_id: str, attestation_nonce: str, key: str) -> dict:
    query = urllib.parse.urlencode({"nonce": attestation_nonce})
    url = f"{_api_base()}/chutes/{urllib.parse.quote(chute_id, safe='')}/evidence?{query}"
    status, raw = _get(url, {"Authorization": f"Bearer {key}", "Accept": "application/json"}, 90)
    if status is None:
        return {"ok": False, "reason": "evidence-unavailable"}
    if status >= 400:
        return {"ok": False, "reason": "evidence-unavailable", "status": status}
    body = _read_json(raw) or {}
    evidence = body.get("evidence") if isinstance(body.get("evidence"), list) else []
    failed = body.get("failed_instance_ids") if isinstance(body.get("failed_instance_ids"), list) else []
    return {"ok": True, "evidence": evidence, "failedInstanceIds": [str(item) for item in failed]}


def forward_invoke(chute_id: str, instance_id: str, nonce: str, ciphertext: bytes) -> dict:
    key = load_chutes_key()
    if not key:
        return {"ok": False, "status": 503, "reason": "key-missing"}
    request = urllib.request.Request(
        f"{_api_base()}/e2e/invoke",
        data=ciphertext,
        headers={
            "Authorization": f"Bearer {key}",
            "X-Chute-Id": chute_id,
            "X-Instance-Id": instance_id,
            "X-E2E-Nonce": nonce,
            "X-E2E-Stream": "false",
            "X-E2E-Path": "/v1/chat/completions",
            "Content-Type": "application/octet-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            status = response.status
            payload = response.read()
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        print(
            f"[TEE][CHUTES] invoke HTTP {exc.code} bytes={len(payload)} response body not logged",
            flush=True,
        )
        return {"ok": False, "status": exc.code, "reason": "chutes_invoke_failed"}
    except (urllib.error.URLError, TimeoutError):
        return {"ok": False, "status": 502, "reason": "invoke-unreachable"}
    if status >= 400:
        print(f"[TEE][CHUTES] invoke HTTP {status} bytes={len(payload)} response body not logged", flush=True)
        return {"ok": False, "status": status, "reason": "chutes_invoke_failed"}
    if not payload or len(payload) > 2_000_000:
        return {"ok": False, "status": 502, "reason": "chutes_invoke_failed"}
    return {"ok": True, "status": 200, "ciphertext": payload}
