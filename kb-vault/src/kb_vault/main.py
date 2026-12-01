"""kb-vault HTTP service. Boots locked. Refuses model keys before it listens."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .ingest import ScannedPdfUnsupported, parse_upload
from .retrieve import rank_chunks, retrieval_method
from .store import Vault, VaultError, VaultLocked

FORBIDDEN = ("LLM_API_KEY", "OPENAI_API_KEY", "CHUTES_API_KEY")
log = logging.getLogger("kb-vault")

for name in FORBIDDEN:
    if os.environ.get(name, "").strip():
        raise SystemExit(f"kb-vault refuses to start: {name} is set. This process never calls a model API.")


def _root() -> Path:
    return Path(os.environ.get("VAULT_DIR", "data/vault")).resolve()


vault = Vault(_root())
app = FastAPI(title="kb-vault", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

MAX_BYTES = 20 * 1024 * 1024


class PassphraseBody(BaseModel):
    passphrase: str = Field(min_length=8, max_length=200)


class WorkspaceBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class RetrieveBody(BaseModel):
    workspace_id: str
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=4, ge=1, le=8)


def _http(exc: VaultError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"error": exc.code})


def _locked() -> HTTPException:
    return HTTPException(status_code=423, detail={"error": "locked", "message": "The vault is locked."})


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
        return vault.unlock(body.passphrase)
    except VaultError as exc:
        raise _http(exc) from exc


@app.post("/vault/lock")
def vault_lock():
    return vault.lock()


@app.get("/workspaces")
def workspaces():
    try:
        return {"workspaces": vault.list_workspaces()}
    except VaultLocked:
        raise _locked()


@app.post("/workspaces")
def create_workspace(body: WorkspaceBody):
    try:
        return vault.create_workspace(body.name)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc


@app.get("/documents")
def documents(workspace_id: str | None = None):
    try:
        return {"documents": vault.list_documents(workspace_id)}
    except VaultLocked:
        raise _locked()


@app.post("/documents")
async def upload_document(workspace_id: str = Form(...), file: UploadFile = File(...)):
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail={"error": "file-too-large"})
    filename = Path(file.filename or "document.txt").name
    try:
        document_sha, chunks = parse_upload(filename, raw)
    except ScannedPdfUnsupported:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "scanned_pdf_unsupported",
                "message": "This PDF has no extractable text. Scanned image PDFs are not indexed.",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc)}) from exc
    try:
        stored = vault.add_document(workspace_id, filename, raw, chunks, document_sha)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    log.info("stored document id=%s chunks=%s bytes=%s", stored["id"], stored["chunkCount"], stored["byteLength"])
    return stored


@app.delete("/documents/{document_id}")
def delete_document(document_id: str):
    try:
        vault.delete_document(document_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    return {"deleted": document_id}


@app.post("/retrieve")
def retrieve(body: RetrieveBody):
    try:
        chunks = vault.chunks_for_workspace(body.workspace_id)
    except VaultLocked:
        raise _locked()
    except VaultError as exc:
        raise _http(exc) from exc
    ranked, method = rank_chunks(body.query, chunks, body.top_k)
    return {"workspace_id": body.workspace_id, "method": method or retrieval_method(), "chunks": ranked}
