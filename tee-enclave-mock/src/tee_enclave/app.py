"""tee-enclave-mock HTTP service.

The demo private key is loaded here. The blind router does not import this module.
When TEE_PROVIDER=chutes, /v1/inference and /v1/attestation refuse. They do not decrypt and they do not publish the demo key.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .chutes.key import chutes_key_configured
from .chutes.session import invoke_chutes_ciphertext, verify_chutes_channel
from .inference import complete
from .keys import load_keys
from .mode import is_chutes_provider, resolve_channel, resolve_inference_mode
from .protocol import REQUEST_INFO, RESPONSE_INFO, b64_bytes, canonical_json, generate_ephemeral, open_seal, seal, sha256_hex, sign_body
from .remote_attestation import fetch_remote_attestation

PORT = int(os.environ.get("PORT") or 8641)
KEYS = load_keys()
_remote = None


def _js_iso(moment: datetime) -> str:
    moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _check_pin() -> None:
    pin_path = os.environ.get("PIN_FILE")
    if not pin_path or not Path(pin_path).is_file():
        return
    pin = json.loads(Path(pin_path).read_text(encoding="utf-8"))
    same = (
        pin.get("encryptionPublicKey") == KEYS["encryptionPublicKey"]
        and pin.get("verifyingKey") == KEYS["verifyingKey"]
        and pin.get("mrEnclave") == KEYS["mrEnclave"]
        and pin.get("hardwareFingerprint") == KEYS["hardwareFingerprint"]
    )
    if not same:
        print(
            "[TEE][PIN-MISMATCH] The public key derived from TEE_KEY_SEED does not match trust/pinned-public.json. "
            "The browser will fail closed. Run python3 scripts/derive_trust.py and rebuild the frontend.",
            flush=True,
        )
    else:
        print("[TEE] Public key matches the pinned trust root in this repository.", flush=True)


def _boot() -> None:
    probe_private, probe_public = generate_ephemeral()
    sealed = seal(probe_private, b64_bytes(KEYS["encryptionPublicKey"]), {"probe": "boot"}, probe_public, REQUEST_INFO)
    opened = open_seal(KEYS["x_private"], probe_public, sealed["nonce"], sealed["ciphertext"], probe_public, REQUEST_INFO)
    if opened.get("probe") != "boot":
        print("[TEE] Boot check failed: the hybrid encryption round trip did not restore the probe.", file=sys.stderr, flush=True)
        raise SystemExit(1)
    print(
        "[TEE] Boot check passed: X25519 + HKDF-SHA256 + AES-256-GCM round trip succeeded. Probe plaintext was not logged.",
        flush=True,
    )
    channel = resolve_channel()
    if channel["channel"] == "chutes":
        print("[TEE][CHUTES] Chutes channel is on. The demo enclave public key is not used for encryption, and /v1/inference refuses to decrypt.", flush=True)
        print(f"[TEE][CHUTES] model={channel['model']} keyConfigured={chutes_key_configured()} key material is not logged", flush=True)
    else:
        print(f"[TEE] Encryption public key {KEYS['encryptionPublicKey']}", flush=True)
        print(f"[TEE] Hardware fingerprint {KEYS['hardwareFingerprint']}", flush=True)
    mode = resolve_inference_mode()
    inference = "chutes" if channel["channel"] == "chutes" else mode["kind"]
    mock = os.environ.get("MOCK_MODE")
    mock_label = "(unset)" if mock is None else mock
    print(
        f"[TEE] MOCK_MODE={mock_label} channel={channel['channel']} inference={inference} provider={channel['provider']}",
        flush=True,
    )


_check_pin()
_boot()


def _remote_attestation() -> dict:
    global _remote
    if _remote is None:
        _remote = fetch_remote_attestation()
    return _remote


def _build_attestation() -> dict:
    issued = datetime.now(timezone.utc)
    expires = issued + timedelta(days=7)
    body = {
        "version": "1.0",
        "type": "mock-tee-attestation",
        "provider": "tee-enclave-mock",
        "teeType": "MOCK_TDX",
        "mrEnclave": KEYS["mrEnclave"],
        "mrSigner": KEYS["mrSigner"],
        "hardwareFingerprint": KEYS["hardwareFingerprint"],
        "measurementDescriptor": KEYS["measurementDescriptor"],
        "signerDescriptor": KEYS["signerDescriptor"],
        "encryptionAlgorithm": "X25519-HKDF-SHA256-AES-256-GCM",
        "encryptionPublicKey": KEYS["encryptionPublicKey"],
        "verifyingKey": KEYS["verifyingKey"],
        "reportData": sha256_hex(f"{KEYS['encryptionPublicKey']}|{KEYS['mrEnclave']}"),
        "issuedAt": _js_iso(issued),
        "expiresAt": _js_iso(expires),
        "reportId": str(uuid.uuid4()),
        "quote": {"format": "mock-v1", "body": "REPLACE_WITH_DCAP_OR_PHALA_QUOTE"},
        "remoteAttestation": _remote_attestation(),
    }
    body["signature"] = sign_body(KEYS["ed_private"], {key: value for key, value in body.items() if key != "signature"})
    return body


def _build_receipt(fields: dict) -> dict:
    body = {
        "v": 1,
        "type": "zero-retention-inference-receipt",
        "receiptId": str(uuid.uuid4()),
        "requestId": fields["requestId"],
        "issuedAt": _js_iso(datetime.now(timezone.utc)),
        "tenantId": fields["tenantId"],
        "model": fields["model"],
        "provider": fields["provider"],
        "stream": False,
        "zeroRetention": True,
        "plaintextPersisted": False,
        "retentionPolicy": "plaintext-discarded-after-response; not logged; not persisted",
        "promptSha256": fields["promptSha256"],
        "completionSha256": fields["completionSha256"],
        "requestCiphertextSha256": fields["requestCiphertextSha256"],
        "calledUpstream": fields["calledUpstream"] is True,
        "inferenceMode": fields.get("inferenceMode") or "stub",
    }
    if fields.get("attempted"):
        body["attempted"] = fields["attempted"]
    return {"body": body, "signature": sign_body(KEYS["ed_private"], body)}


def _cors_headers() -> list[tuple[bytes, bytes]]:
    origin = (os.environ.get("CORS_ORIGIN") or "*").encode()
    return [
        (b"access-control-allow-origin", origin),
        (b"access-control-allow-headers", b"Content-Type, Authorization, X-Request-Id, X-Tenant-Id"),
        (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
    ]


class CorsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": _cors_headers()})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.extend(_cors_headers())
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


def _json(payload, status: int = 200) -> JSONResponse:
    response = JSONResponse(payload, status_code=status)
    response.headers["content-type"] = "application/json; charset=utf-8"
    return response


app = FastAPI()
app.add_middleware(CorsMiddleware)


@app.on_event("startup")
def _listening() -> None:
    print(f"[TEE] Confidential inference node listening on 0.0.0.0:{PORT}", flush=True)


@app.get("/health")
def health():
    mock = os.environ.get("MOCK_MODE")
    return _json(
        {
            "ok": True,
            "service": "tee-enclave-mock",
            "provider": os.environ.get("TEE_PROVIDER") or "mock",
            "stream": False,
            "holdsPrivateKey": True,
            "mockMode": mock if mock is not None else None,
            "channel": resolve_channel()["channel"],
            "inference": "chutes" if is_chutes_provider() else resolve_inference_mode()["kind"],
            "publicKeyOnlyAt": "/v1/attestation",
        }
    )


@app.get("/v1/channel")
def channel():
    current = resolve_channel()
    return _json(
        {
            "provider": current["provider"],
            "channel": current["channel"],
            "model": current["model"] if current["channel"] == "chutes" else "",
            "chuteId": "",
            "keyConfigured": chutes_key_configured() if current["channel"] == "chutes" else False,
            "stream": False,
        }
    )


@app.get("/v1/attestation")
def attestation():
    if is_chutes_provider():
        return _json(
            {"error": "chutes_channel", "message": "Chutes mode does not publish the demo enclave public key."},
            409,
        )
    return _json(_build_attestation())


@app.get("/v1/adapter")
def adapter():
    return _json(
        {
            "active": resolve_channel() if is_chutes_provider() else resolve_inference_mode(),
            "mockMode": os.environ.get("MOCK_MODE") if os.environ.get("MOCK_MODE") is not None else None,
            "implemented": ["mock", "openai-compatible", "phala-redpill", "near-ai", "chutes"],
            "note": (
                "MOCK_MODE=true forces the demo stub and does not override TEE_PROVIDER=chutes. "
                "A failed Chutes attestation does not fall back to the demo public key. "
                "Other real adapters fall back to the stub when configuration is missing or the call fails, "
                "and the receipt sets calledUpstream=false."
            ),
        }
    )


@app.post("/v1/chutes/verify")
async def chutes_verify(request: Request):
    if not is_chutes_provider():
        return _json({"error": "chutes_disabled"}, 409)
    try:
        raw = await request.body()
        body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        if not isinstance(body, dict):
            body = {}
        result = await asyncio.to_thread(
            verify_chutes_channel,
            body.get("attestationNonce"),
            body.get("excludeInstanceIds"),
        )
        return _json(result["body"], result["http"])
    except Exception as exc:
        print(f"[TEE][CHUTES] verify failed name={type(exc).__name__}", flush=True)
        return _json(
            {
                "provider": "chutes",
                "stream": False,
                "verified": False,
                "confidentialCompute": False,
                "reason": "verify-failed",
                "instances": [],
            },
            500,
        )


@app.post("/v1/chutes/invoke")
async def chutes_invoke(request: Request):
    if not is_chutes_provider():
        return _json({"error": "chutes_disabled"}, 409)
    try:
        raw = await request.body()
        body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        if not isinstance(body, dict):
            body = {}
        result = await asyncio.to_thread(invoke_chutes_ciphertext, body)
        return _json(result["body"], result["http"])
    except Exception as exc:
        print(f"[TEE][CHUTES] invoke failed name={type(exc).__name__}", flush=True)
        return _json({"error": "invoke-failed"}, 500)


@app.post("/v1/inference")
async def inference(request: Request):
    if is_chutes_provider():
        print("[TEE][CHUTES] Refusing /v1/inference. This process does not decrypt the user request.", flush=True)
        return _json(
            {"error": "chutes_channel", "message": "Chutes mode does not decrypt the user request in this process."},
            409,
        )
    raw = await request.body()
    if len(raw) > 4 * 1024 * 1024:
        return _json({"error": "payload_too_large"}, 413)
    try:
        body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _json({"error": "bad_json"}, 400)
    if not isinstance(body, dict):
        body = {}
    if body.get("stream") is not False:
        return _json(
            {"error": "stream_must_be_false", "message": "v1 accepts a whole payload only. stream must be false."},
            400,
        )
    if not isinstance(body.get("messages"), str) or not isinstance(body.get("ephemeralPublicKey"), str) or not isinstance(body.get("nonce"), str):
        return _json({"error": "ciphertext_required"}, 400)
    ephemeral = b64_bytes(body["ephemeralPublicKey"])
    try:
        inner = open_seal(
            KEYS["x_private"],
            ephemeral,
            body["nonce"],
            body["messages"],
            ephemeral,
            REQUEST_INFO,
        )
    except Exception:
        print("[TEE] Ciphertext decryption failed. The ciphertext and the attempt were not logged.", flush=True)
        return _json({"error": "decrypt_failed"}, 400)
    if not isinstance(inner, dict) or not isinstance(inner.get("messages"), list) or not inner["messages"]:
        return _json({"error": "bad_payload"}, 400)
    plain_chars = 0
    for message in inner["messages"]:
        content = message.get("content") if isinstance(message, dict) else ""
        if isinstance(content, str):
            plain_chars += len(content)
    print(
        f"[TEE][DECRYPTED-INSIDE-ENCLAVE] Decrypted inside the enclave. Plaintext stays in process memory. Log records length only chars={plain_chars}",
        flush=True,
    )
    try:
        result = complete(inner["messages"], inner.get("model") or body.get("model"))
    except Exception as exc:
        code = getattr(exc, "code", None) or "inference_failed"
        print(f"[TEE][ADAPTER] Inference failed. Falling back to the demo stub code={code}", flush=True)
        result = {
            "content": "The encrypted channel received the request. There is nothing to quote.",
            "model": "local-stub",
            "provider": "local-stub",
            "stub": True,
            "calledUpstream": False,
            "inferenceMode": "stub",
            "attempted": "inference-failed",
        }
    sealed = seal(
        KEYS["x_private"],
        ephemeral,
        {
            "content": result["content"],
            "model": result["model"],
            "provider": result["provider"],
            "stub": result["stub"],
            "calledUpstream": result["calledUpstream"] is True,
            "inferenceMode": result.get("inferenceMode") or "stub",
        },
        ephemeral,
        RESPONSE_INFO,
    )
    prompt_sha = sha256_hex(canonical_json(inner).encode("utf-8"))
    completion_sha = sha256_hex(result["content"])
    request_sha = sha256_hex(body["messages"])
    receipt = _build_receipt(
        {
            "requestId": request.headers.get("x-request-id") or str(uuid.uuid4()),
            "tenantId": request.headers.get("x-tenant-id") or "unknown",
            "model": result["model"],
            "provider": result["provider"],
            "promptSha256": prompt_sha,
            "completionSha256": completion_sha,
            "requestCiphertextSha256": request_sha,
            "calledUpstream": result["calledUpstream"] is True,
            "inferenceMode": result.get("inferenceMode") or "stub",
            "attempted": result.get("attempted") or "",
        }
    )
    print(
        f"[TEE][ZERO-RETENTION] Answer re-encrypted and receipt {receipt['body']['receiptId']} signed. "
        "The plaintext answer is not written to disk or to the log.",
        flush=True,
    )
    return _json(
        {
            "id": f"chatcmpl-{receipt['body']['receiptId']}",
            "object": "chat.completion",
            "stream": False,
            "encrypted": True,
            "nonce": sealed["nonce"],
            "ciphertext": sealed["ciphertext"],
            "model": result["model"],
            "provider": result["provider"],
            "receipt": receipt,
        }
    )


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning", access_log=False)
