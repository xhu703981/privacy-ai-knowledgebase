"""Blind router.

This process holds no enclave private key and no model API key.
It maps the API key to a tenant, counts ciphertext bytes, and forwards the bytes unchanged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .anchor import anchor_ciphertext_forward, anchor_mode_label, anchor_receipt, get_anchor, js_iso
from .limiter import bucket_key, take
from .metrics import note_forward, note_reject, note_request, render as render_metrics

FORBIDDEN_NAMES = (
    "TEE_KEY_SEED",
    "TEE_PRIVATE_KEY",
    "LLM_API_KEY",
    "PHALA_API_KEY",
    "NEAR_AI_API_KEY",
    "CHUTES_API_KEY",
    "CHUTES_KEY",
    "CHUTES_API_TOKEN",
    "CHUTES_KEY_DIR",
)
CJK = re.compile(r"[\u4e00-\u9fff]")
ID_OK = re.compile(r"^[0-9a-fA-F-]{8,80}$")
ANCHOR_ID = re.compile(r"^[A-Za-z0-9-]{8,80}$")
B64_LOOSE = re.compile(r"^[A-Za-z0-9+/=\s]+$")
B64_TIGHT = re.compile(r"^[A-Za-z0-9+/=]+$")
ROLE_FIELD = re.compile(r'"role"\s*:')
CONTENT_FIELD = re.compile(r'"content"\s*:')
MESSAGES_FIELD = re.compile(r'"messages"\s*:')
BODY_LIMIT = 4 * 1024 * 1024

_forbidden = [name for name in FORBIDDEN_NAMES if str(os.environ.get(name) or "").strip()]
_leaked = any(isinstance(value, str) and "cpk_" in value for value in os.environ.values())
if _forbidden or _leaked:
    print(
        "[BLIND-ROUTER][REFUSE] The environment contains an enclave private key, a model key, or a Chutes key. "
        "The blind router will not hold that material. Exiting.",
        file=sys.stderr,
        flush=True,
    )
    raise SystemExit(1)

PORT = int(os.environ.get("PORT") or 8640)
TEE_UPSTREAM = os.environ.get("TEE_UPSTREAM") or "http://127.0.0.1:8641"
USAGE_FILE = Path(os.environ.get("USAGE_FILE") or Path.cwd() / "data" / "usage.json")
DEMO_API_KEY = os.environ.get("DEMO_API_KEY") or "sk-demo-blind-router"
TENANT = {
    "id": os.environ.get("TENANT_ID") or "demo-enterprise",
    "name": os.environ.get("TENANT_NAME") or "Acme",
    "apiKey": DEMO_API_KEY,
    "plan": os.environ.get("TENANT_PLAN") or "pilot",
}

print("[BLIND-ROUTER] Startup check passed: this process has no enclave private key and no model API key.", flush=True)
print(
    f"[BLIND-ROUTER] Upstream enclave {TEE_UPSTREAM}. This service does not modify ciphertext and has no decrypt step.",
    flush=True,
)
print(
    f"[BLIND-ROUTER] Anchor mode {anchor_mode_label()}. The ledger stores receipt digests only. "
    "Without a chain key the transaction hash is simulated and is not broadcast.",
    flush=True,
)


def _hashes_equal(left, right) -> bool:
    left_digest = hashlib.sha256(str(left).encode("utf-8")).digest()
    right_digest = hashlib.sha256(str(right).encode("utf-8")).digest()
    return hmac.compare_digest(left_digest, right_digest)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    match = re.match(r"^Bearer\s+(\S+)\s*$", header, re.IGNORECASE)
    return match.group(1) if match else ""


def _load_usage() -> dict:
    try:
        return json.loads(USAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"tenants": {}}


def _save_usage(store: dict) -> None:
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    USAGE_FILE.write_text(json.dumps(store, indent=2), encoding="utf-8")


def _tenant_usage() -> dict:
    store = _load_usage()
    return store.get("tenants", {}).get(TENANT["id"]) or {
        "requests": 0,
        "ciphertextBytesIn": 0,
        "ciphertextBytesOut": 0,
        "lastRequestAt": None,
    }


def _record_forward(bytes_in: int, bytes_out: int) -> dict:
    store = _load_usage()
    tenants = store.setdefault("tenants", {})
    current = tenants.get(TENANT["id"]) or {
        "requests": 0,
        "ciphertextBytesIn": 0,
        "ciphertextBytesOut": 0,
        "lastRequestAt": None,
    }
    current["requests"] += 1
    current["ciphertextBytesIn"] += bytes_in
    current["ciphertextBytesOut"] += bytes_out
    current["lastRequestAt"] = js_iso()
    tenants[TENANT["id"]] = current
    _save_usage(store)
    return current


def _json(payload, status: int = 200, headers: dict | None = None) -> JSONResponse:
    response = JSONResponse(payload, status_code=status)
    response.headers["content-type"] = "application/json; charset=utf-8"
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


def _unauthorized():
    print("[BLIND-ROUTER] Rejected a request that failed tenant authentication. The key and the body were not logged.", flush=True)
    return _json({"error": "unauthorized", "message": "The enterprise API key is not valid."}, 401)


def _require_tenant(request: Request):
    presented = _bearer(request)
    if not presented or not _hashes_equal(presented, TENANT["apiKey"]):
        return None
    return TENANT


def _cors_headers() -> list[tuple[bytes, bytes]]:
    origin = os.environ.get("CORS_ORIGIN") or "*"
    return [
        (b"access-control-allow-origin", origin.encode()),
        (b"access-control-allow-headers", b"Content-Type, Authorization, X-Request-Id"),
        (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
        (
            b"access-control-expose-headers",
            b"X-Blind-Router, X-Usage-Requests, X-Anchor-Tx, X-Anchor-Mode, X-Anchor-Receipt-Sha256, X-Anchor-Status",
        ),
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


app = FastAPI()
app.add_middleware(CorsMiddleware)


@app.on_event("startup")
def _listening() -> None:
    print(f"[BLIND-ROUTER] Listening on 0.0.0.0:{PORT} tenant={TENANT['id']} usage={USAGE_FILE}", flush=True)


@app.get("/metrics")
def metrics():
    return Response(
        content=render_metrics(),
        headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"},
    )


@app.get("/health")
def health():
    return _json(
        {
            "ok": True,
            "service": "blind-router",
            "holdsPrivateKey": False,
            "stream": False,
            "upstream": TEE_UPSTREAM,
            "plaintextLogged": False,
            "anchor": anchor_mode_label(),
        }
    )


@app.get("/v1/tenants/me")
def tenant_me(request: Request):
    if _require_tenant(request) is None:
        return _unauthorized()
    return _json({"id": TENANT["id"], "name": TENANT["name"], "plan": TENANT["plan"]})


@app.get("/v1/usage")
def usage(request: Request):
    if _require_tenant(request) is None:
        return _unauthorized()
    current = _tenant_usage()
    return _json(
        {
            "tenantId": TENANT["id"],
            "name": TENANT["name"],
            "plan": TENANT["plan"],
            **current,
            "plaintextLogged": False,
        }
    )


@app.get("/v1/anchors/{receipt_id}")
def read_anchor(receipt_id: str, request: Request):
    if _require_tenant(request) is None:
        return _unauthorized()
    if not ANCHOR_ID.match(receipt_id):
        return _json({"error": "bad_id"}, 400)
    record = get_anchor(receipt_id)
    if record is None:
        return _json({"error": "not_found"}, 404)
    return _json(record)


def _request_id(request: Request) -> str:
    return request.headers.get("x-request-id") or str(uuid.uuid4())


def _anchor_headers(anchor: dict | None, usage_row: dict) -> dict:
    headers = {
        "X-Blind-Router": "ciphertext-passthrough",
        "X-Usage-Requests": str(usage_row["requests"]),
    }
    if anchor:
        headers["X-Anchor-Tx"] = anchor["txHash"]
        headers["X-Anchor-Mode"] = anchor["mode"]
        headers["X-Anchor-Receipt-Sha256"] = anchor["receiptSha256"]
        headers["X-Anchor-Status"] = "anchored"
    return headers


def _passthrough(upstream: httpx.Response, usage_row: dict, anchor: dict | None) -> Response:
    content_type = upstream.headers.get("content-type") or "application/json"
    headers = _anchor_headers(anchor, usage_row)
    headers["Content-Type"] = content_type
    return Response(content=upstream.content, status_code=upstream.status_code, headers=headers)


async def _forward_chutes(request: Request, raw: bytes, body: dict):
    allowed = {"stream", "provider", "chuteId", "instanceId", "ciphertext", "e2ePath"}
    unexpected = [key for key in body.keys() if key not in allowed]
    if unexpected or body.get("stream") is not False or body.get("provider") != "chutes" or body.get("e2ePath") != "/v1/chat/completions":
        return _json({"error": "unexpected_field", "message": "A Chutes request accepts encrypted fields only."}, 400)
    if not isinstance(body.get("chuteId"), str) or not ID_OK.match(body["chuteId"]):
        return _json({"error": "bad_instance"}, 400)
    if not isinstance(body.get("instanceId"), str) or not ID_OK.match(body["instanceId"]):
        return _json({"error": "bad_instance"}, 400)
    ciphertext = re.sub(r"\s+", "", body["ciphertext"]) if isinstance(body.get("ciphertext"), str) else ""
    if not B64_TIGHT.match(ciphertext) or len(ciphertext) < 1488:
        return _json({"error": "ciphertext_required"}, 400)
    serialized = json.dumps(body, ensure_ascii=False)
    if CJK.search(serialized) or ROLE_FIELD.search(serialized) or CONTENT_FIELD.search(serialized) or MESSAGES_FIELD.search(serialized):
        print("[BLIND-ROUTER][REJECT] Chutes body contains plaintext or a message field. Not forwarded.", flush=True)
        note_reject("plaintext_rejected")
        return _json({"error": "plaintext_rejected"}, 400)

    request_id = _request_id(request)
    ciphertext_sha = hashlib.sha256(ciphertext.encode("utf-8")).hexdigest()
    head = ciphertext[:48]
    print("======== BLIND ROUTER ========", flush=True)
    print("[BLIND-ROUTER][CIPHERTEXT-ONLY] This is a Chutes E2EE ciphertext. This process has no private key and will not decrypt it.", flush=True)
    print(
        f"[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant={TENANT['id']} requestId={request_id} provider=chutes "
        f"instance={body['instanceId']} bytes={len(ciphertext)} sha256={ciphertext_sha} head={head}…",
        flush=True,
    )
    print("[BLIND-ROUTER][CIPHERTEXT-ONLY] If the head above can be read as a question or a document, this demo has failed.", flush=True)
    print("==============================================", flush=True)
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            upstream = await client.post(
                f"{TEE_UPSTREAM.rstrip('/')}/v1/chutes/invoke",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-Tenant-Id": TENANT["id"],
                    "X-Request-Id": request_id,
                },
            )
    except httpx.HTTPError as exc:
        print(f"[BLIND-ROUTER] Upstream enclave is unreachable: {exc}", flush=True)
        note_reject("upstream_error")
        return _json({"error": "upstream_unreachable"}, 502)
    response_bytes = upstream.content
    note_forward(len(ciphertext))
    usage = _record_forward(len(ciphertext), len(response_bytes))
    print(
        f"[BLIND-ROUTER][CIPHERTEXT-ONLY] Returned the Chutes response unchanged bytes={len(response_bytes)} "
        f"requests={usage['requests']}. The body was not decrypted.",
        flush=True,
    )
    anchor = None
    if upstream.is_success:
        try:
            parsed = json.loads(response_bytes.decode("utf-8"))
            forward_id = parsed.get("forwardId") if isinstance(parsed, dict) else None
            if (
                parsed.get("provider") == "chutes"
                and parsed.get("instanceId") == body["instanceId"]
                and parsed.get("chuteId") == body["chuteId"]
                and isinstance(parsed.get("ciphertext"), str)
                and isinstance(forward_id, str)
                and ANCHOR_ID.match(forward_id)
            ):
                anchor = anchor_ciphertext_forward(
                    {
                        "forwardId": forward_id,
                        "requestCiphertext": ciphertext,
                        "responseCiphertext": parsed["ciphertext"],
                        "instanceId": parsed["instanceId"],
                        "chuteId": parsed["chuteId"],
                    }
                )
        except Exception:
            print("[BLIND-ROUTER][ANCHOR] Anchor skipped. The response body was not logged.", flush=True)
    return _passthrough(upstream, usage, anchor)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    note_request()
    host = request.client.host if request.client else ""
    decision = take(bucket_key(request.headers.get("x-tenant-id"), host))
    if not decision.allowed:
        note_reject("rate_limited")
        print("[BLIND-ROUTER] Rejected a request that exceeded the tenant bucket. The body was not forwarded.", flush=True)
        return _json(
            {"error": "rate_limited", "message": "The tenant bucket is empty."},
            429,
            {"Retry-After": str(decision.retry_after)},
        )
    if _require_tenant(request) is None:
        return _unauthorized()
    raw = await request.body()
    if len(raw) > BODY_LIMIT:
        note_reject("payload_too_large")
        return _json({"error": "payload_too_large"}, 413)
    try:
        body = json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError):
        note_reject("bad_json")
        return _json({"error": "bad_json"}, 400)
    if not isinstance(body, dict):
        body = {}
    if body.get("provider") == "chutes":
        return await _forward_chutes(request, raw, body)
    if body.get("stream") is not False:
        return _json(
            {
                "error": "stream_must_be_false",
                "message": "v1 accepts only a whole-payload ciphertext request with stream:false",
            },
            400,
        )
    allowed = {"stream", "model", "ephemeralPublicKey", "nonce", "messages"}
    unexpected = [key for key in body.keys() if key not in allowed]
    if unexpected:
        print(
            f"[BLIND-ROUTER][REJECT] Unexpected fields {','.join(unexpected)}. Not forwarded, so plaintext cannot ride in an extra field.",
            flush=True,
        )
        return _json(
            {
                "error": "unexpected_field",
                "message": "Accepted fields are stream, model, ephemeralPublicKey, nonce, and messages.",
            },
            400,
        )
    model = body.get("model")
    if model is not None and (not isinstance(model, str) or len(model) > 80 or CJK.search(model)):
        return _json(
            {"error": "bad_model", "message": "model is a billing label and cannot carry a question or a document."},
            400,
        )
    if isinstance(body.get("messages"), list):
        print("[BLIND-ROUTER][REJECT] messages is an array. That is a plaintext chat structure. Not forwarded.", flush=True)
        note_reject("plaintext_rejected")
        return _json(
            {
                "error": "plaintext_rejected",
                "message": "messages must be a ciphertext string, not a plaintext message array.",
            },
            400,
        )
    messages = body.get("messages")
    if not isinstance(messages, str) or not B64_LOOSE.match(messages) or len(messages) < 32:
        return _json({"error": "ciphertext_required", "message": "messages must be Base64 ciphertext."}, 400)
    if not isinstance(body.get("ephemeralPublicKey"), str) or not isinstance(body.get("nonce"), str):
        return _json(
            {"error": "missing_ephemeral_key", "message": "The ephemeral public key or nonce is missing."},
            400,
        )
    serialized = json.dumps(body, ensure_ascii=False)
    if ROLE_FIELD.search(serialized) or CONTENT_FIELD.search(serialized):
        print("[BLIND-ROUTER][REJECT] Request JSON contains role/content. Treated as plaintext and not forwarded.", flush=True)
        note_reject("plaintext_rejected")
        return _json({"error": "plaintext_rejected", "message": "The request body contains a plaintext message field."}, 400)

    request_id = _request_id(request)
    ciphertext_sha = hashlib.sha256(messages.encode("utf-8")).hexdigest()
    head = messages[:48]
    print("======== BLIND ROUTER ========", flush=True)
    print("[BLIND-ROUTER][CIPHERTEXT-ONLY] messages is Base64 ciphertext. This process has no private key and will not decrypt it.", flush=True)
    print(
        f"[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant={TENANT['id']} requestId={request_id} model={model or '-'} "
        f"bytes={len(messages)} sha256={ciphertext_sha} head={head}…",
        flush=True,
    )
    print("[BLIND-ROUTER][CIPHERTEXT-ONLY] If the head above can be read as a question or a document, this demo has failed.", flush=True)
    print("==============================================", flush=True)
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            upstream = await client.post(
                f"{TEE_UPSTREAM.rstrip('/')}/v1/inference",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-Tenant-Id": TENANT["id"],
                    "X-Request-Id": request_id,
                },
            )
    except httpx.HTTPError as exc:
        print(f"[BLIND-ROUTER] Upstream enclave is unreachable: {exc}", flush=True)
        note_reject("upstream_error")
        return _json({"error": "upstream_unreachable"}, 502)
    response_bytes = upstream.content
    note_forward(len(messages))
    usage = _record_forward(len(messages), len(response_bytes))
    print(
        f"[BLIND-ROUTER][CIPHERTEXT-ONLY] Returned the enclave response unchanged bytes={len(response_bytes)} "
        f"requests={usage['requests']}. The body was not decrypted.",
        flush=True,
    )
    anchor = None
    if upstream.is_success:
        try:
            parsed = json.loads(response_bytes.decode("utf-8"))
            receipt = parsed.get("receipt") if isinstance(parsed, dict) else None
            if isinstance(receipt, dict) and receipt.get("body") and receipt.get("signature"):
                anchor = anchor_receipt(receipt)
        except Exception:
            print("[BLIND-ROUTER][ANCHOR] Anchor skipped. The response body was not logged.", flush=True)
    return _passthrough(upstream, usage, anchor)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
