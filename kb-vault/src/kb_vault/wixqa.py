"""Load the Wix/WixQA enterprise help-center corpus into a vault workspace.

Articles are stored as encrypted originals. The vault worker chunks them
with `parse_upload` and then indexes them. `ingest_records` waits until that
index step has finished.
"""

from __future__ import annotations

import json
from pathlib import Path

from .ingest import parse_upload


def article_filename(article_id: str) -> str:
    return f"wix-{article_id}.txt"


def article_id_from_filename(filename: str) -> str:
    name = filename or ""
    if name.startswith("wix-") and name.endswith(".txt"):
        return name[len("wix-") : -len(".txt")]
    return ""


def iter_corpus(path: Path):
    """Yield Hugging Face article records from JSONL or a JSON array."""
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("["):
        records = json.loads(text)
        for record in records:
            yield record
        return
    for line in text.splitlines():
        line = line.strip()
        if line:
            yield json.loads(line)


def article_bytes(record: dict) -> bytes:
    body = record.get("contents") or record.get("text") or ""
    title = (record.get("title") or "").strip()
    if title and title not in body[: len(title) + 8]:
        body = f"{title}\n\n{body}"
    return body.replace("\r\n", "\n").encode("utf-8")


def ingest_records(vault, workspace_id: str, records, limit: int | None = None) -> dict:
    """Store originals, then wait until the worker has indexed them."""
    errors = 0
    seen = 0
    document_ids: list[str] = []
    for record in records:
        if limit is not None and seen >= limit:
            break
        seen += 1
        article_id = str(record.get("id") or "").strip()
        if not article_id:
            errors += 1
            continue
        raw = article_bytes(record)
        if not raw.strip():
            continue
        filename = article_filename(article_id)
        try:
            stored = vault.add_document(workspace_id, filename, raw)
        except Exception as exc:
            errors += 1
            if errors <= 5:
                print(f"Error ingesting {article_id}: {exc}")
            continue
        document_ids.append(stored["id"])
    vault.process_available()
    ingested = 0
    total_chunks = 0
    for document_id in document_ids:
        status = vault.document_status(document_id)
        if status["status"] in {"indexed", "embedded"}:
            ingested += 1
            total_chunks += int(status["chunkCount"])
        else:
            errors += 1
            if errors <= 5:
                print(f"Ingest status {status['filename']}: {status['status']} {status['error']}")
    return {
        "ingested": ingested,
        "total_chunks": total_chunks,
        "errors": errors,
        "seen": seen,
    }


def ingest_corpus_file(vault, workspace_id: str, path: Path, limit: int | None = None) -> dict:
    return ingest_records(vault, workspace_id, iter_corpus(path), limit=limit)


def chunks_from_records(records, limit: int | None = None) -> list[dict]:
    """Build the chunk dicts `rank_chunks` expects, without opening the database."""
    chunks: list[dict] = []
    seen = 0
    for record in records:
        if limit is not None and seen >= limit:
            break
        seen += 1
        article_id = str(record.get("id") or "").strip()
        raw = article_bytes(record)
        if not article_id or not raw.strip():
            continue
        filename = article_filename(article_id)
        _document_sha, parsed = parse_upload(filename, raw)
        for chunk in parsed:
            chunks.append(
                {
                    "chunk_id": f"{article_id}:{chunk.chunk_index}",
                    "document_id": article_id,
                    "filename": filename,
                    "location": chunk.location,
                    "text": chunk.text,
                    "chunk_sha256": chunk.chunk_sha256,
                    "embedding": None,
                }
            )
    return chunks
