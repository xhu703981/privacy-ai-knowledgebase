"""Local knowledge vault. It runs on the user's machine and boots locked.

The database key stays in this process. Questions are answered by calling the
Chutes API with the user's own key. That key is not the database key.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .chutes import ChutesError, chutes_model, complete_chat
from .retrieve import last_retrieval_filter, rank_chunks, retrieval_method
from .store import Vault, VaultError, VaultLocked

log = logging.getLogger("kb-vault")


def _root() -> Path:
    return Path(os.environ.get("VAULT_DIR", "data/vault")).resolve()


vault = Vault(_root())
_session_token: str | None = None
WORKBENCH_ORIGIN = "http://127.0.0.1:4317"


def _loopback_ports() -> set[str]:
    ports: set[str] = set()
    for name in ("PORT", "VAULT_PUBLISHED_PORT"):
        value = os.environ.get(name, "").strip()
        if value.isdigit():
            ports.add(value)
    if not ports:
        ports.add("8642")
    return ports


def _allowed_hosts() -> set[str]:
    hosts: set[str] = set()
    for port in _loopback_ports():
        hosts.add(f"127.0.0.1:{port}")
        hosts.add(f"localhost:{port}")
    return hosts


class LoopbackHostMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host = request.headers.get("host", "").strip().lower()
        if host not in _allowed_hosts():
            return JSONResponse(status_code=400, content={"detail": {"error": "bad-host"}})
        return await call_next(request)


app = FastAPI(title="kb-vault", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[WORKBENCH_ORIGIN],
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
)
app.add_middleware(LoopbackHostMiddleware)

MAX_BYTES = 20 * 1024 * 1024


class PassphraseBody(BaseModel):
    passphrase: str = Field(min_length=8, max_length=200)


class WorkspaceBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class RetrieveBody(BaseModel):
    workspace_id: str
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=4, ge=1, le=8)


class AskBody(BaseModel):
    workspace_id: str
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=4, ge=1, le=8)
    chutes_api_key: str = Field(default="", max_length=400)


def _http(exc: VaultError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"error": exc.code})


def _locked() -> HTTPException:
    return HTTPException(status_code=423, detail={"error": "locked", "message": "The vault is locked."})


def _presented_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def _token_ok(authorization: str | None) -> bool:
    presented = _presented_token(authorization)
    expected = _session_token or ""
    matched = hmac.compare_digest(
        hashlib.sha256(presented.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )
    return bool(expected) and matched


def _require_session(authorization: Annotated[str | None, Header()] = None) -> None:
    if not vault.status()["unlocked"]:
        raise _locked()
    if not _token_ok(authorization):
        raise HTTPException(status_code=401, detail={"error": "unauthorized"})


def _issue_token() -> str:
    global _session_token
    _session_token = secrets.token_urlsafe(32)
    return _session_token


def _clear_token() -> None:
    global _session_token
    _session_token = None


@app.get("/health")
def health():
    state = vault.status()
    return {"ok": True, "service": "kb-vault", "unlocked": state["unlocked"], "initialized": state["initialized"]}


@app.get("/vault/status")
def vault_status():
    return vault.status()


@app.post("/vault/init")
def vault_init(body: PassphraseBody):
    try:
        return vault.init(body.passphrase)
    except VaultError as exc:
        raise _http(exc) from exc


@app.post("/vault/unlock")
def vault_unlock(body: PassphraseBody):
    try:
        state = vault.unlock(body.passphrase)
    except VaultError as exc:
        raise _http(exc) from exc
    vault.start_worker()
    return {**state, "token": _issue_token()}


@app.post("/vault/lock")
def vault_lock(_auth: None = Depends(_require_session)):
    try:
        return vault.lock()
    finally:
        _clear_token()


@app.get("/workspaces")
def workspaces(_auth: None = Depends(_require_session)):
    try:
        return {"workspaces": vault.list_workspaces()}
    except VaultLocked:
        raise _locked()


@app.post("/workspaces")
def create_workspace(body: WorkspaceBody, _auth: None = Depends(_require_session)):
    try:
        return vault.create_workspace(body.name)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc


@app.get("/documents")
def documents(workspace_id: str | None = None, _auth: None = Depends(_require_session)):
    try:
        return {"documents": vault.list_documents(workspace_id)}
    except VaultLocked:
        raise _locked()


@app.post("/documents")
async def upload_document(
    workspace_id: str = Form(...),
    file: UploadFile = File(...),
    _auth: None = Depends(_require_session),
):
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail={"error": "file-too-large"})
    filename = Path(file.filename or "document.txt").name
    try:
        stored = vault.add_document(workspace_id, filename, raw)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    log.info("stored document id=%s bytes=%s", stored["id"], stored["byteLength"])
    return stored


@app.get("/documents/{document_id}/status")
def document_status(document_id: str, _auth: None = Depends(_require_session)):
    try:
        return vault.document_status(document_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc


@app.post("/documents/{document_id}/retry")
def retry_document(document_id: str, _auth: None = Depends(_require_session)):
    try:
        return vault.retry_document(document_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc


@app.delete("/documents/{document_id}")
def delete_document(document_id: str, _auth: None = Depends(_require_session)):
    try:
        vault.delete_document(document_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    return {"deleted": document_id}


@app.post("/retrieve")
def retrieve(body: RetrieveBody, _auth: None = Depends(_require_session)):
    try:
        chunks = vault.chunks_for_workspace(body.workspace_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    ranked, method = rank_chunks(body.query, chunks, body.top_k, body.workspace_id)
    report = last_retrieval_filter()
    return {
        "workspace_id": body.workspace_id,
        "method": method or retrieval_method(),
        "min_cosine": report["min_cosine"],
        "filtered_chunks": report["filtered_chunks"],
        "chunks": ranked,
    }


def _passages(chunks: list[dict]) -> str:
    if not chunks:
        return "No passages were retrieved."
    blocks = []
    for index, chunk in enumerate(chunks, start=1):
        blocks.append(f"--- passage {index} | {chunk['filename']} | {chunk['location']} ---\n{chunk['text']}")
    return "\n\n".join(blocks)


@app.post("/ask")
def ask(body: AskBody, _auth: None = Depends(_require_session)):
    """Retrieve locally, then send the question and those passages to Chutes."""
    key = body.chutes_api_key.strip() or os.environ.get("CHUTES_API_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=400, detail={"error": "chutes-key-missing"})
    try:
        chunks = vault.chunks_for_workspace(body.workspace_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    ranked, method = rank_chunks(body.query, chunks, body.top_k, body.workspace_id)
    report = last_retrieval_filter()
    messages = [
        {
            "role": "system",
            "content": "Answer the question using the passages. If they do not contain the answer, say so.",
        },
        {
            "role": "user",
            "content": f"Passages:\n{_passages(ranked)}\n\nQuestion: {body.query}",
        },
    ]
    try:
        answer = complete_chat(key, messages)
    except ChutesError as exc:
        raise HTTPException(status_code=exc.status, detail={"error": exc.code}) from exc
    log.info("asked chutes model=%s passages=%s", chutes_model(), len(ranked))
    return {
        "workspace_id": body.workspace_id,
        "method": method or retrieval_method(),
        "min_cosine": report["min_cosine"],
        "filtered_chunks": report["filtered_chunks"],
        "model": chutes_model(),
        "answer": answer,
        "chunks": ranked,
    }
