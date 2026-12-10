"""SQLCipher vault. The DEK lives only in this process, and only while unlocked.

Upload stores the encrypted original and returns. A worker in this process
then chunks, indexes, and embeds that original. The job rows live in the
same database, so a restart continues from the last finished stage.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import sqlcipher3

from . import embed as embed_mod
from . import ingest as ingest_mod
from .crypto import decrypt_blob, derive_kek, encrypt_blob, new_dek, unwrap_dek, wrap_dek, zeroize
from .embed import VECTOR_DIM, embed_passages, embeddings_enabled, model_available
from .ingest import ParsedChunk, ScannedPdfUnsupported
from .retrieve import drop_bm25_cache
from .retrieve import invalidate_bm25 as _drop_bm25

log = logging.getLogger("kb-vault.ingest")

DEFAULT_WORKSPACES = (
    ("general", "General"),
    ("legal", "Legal"),
    ("finance", "Finance"),
)

_PARSE_ERRORS = {"empty-text", "empty-docx", "empty-xlsx", "empty-csv", "unsupported-type"}


class WorkerInterrupted(Exception):
    """A test or a shutdown stopped the worker between committed stages."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# Documents indexed in one commit when each file fits in a single chunk batch.
INDEX_DOC_BATCH = 256
# Idle wait. Enqueue sets _wake. This timeout is only the fallback if that poke is missed.
IDLE_POLL_S = 30.0


def _batch_size() -> int:
    raw = os.environ.get("INGEST_BATCH", "32")
    try:
        size = int(raw)
    except (TypeError, ValueError):
        return 32
    return min(500, max(1, size))


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _fail_code(exc: Exception) -> str:
    if isinstance(exc, ScannedPdfUnsupported):
        return "scanned_pdf_unsupported"
    if isinstance(exc, ValueError) and str(exc) in _PARSE_ERRORS:
        return str(exc)
    return "parse-failed"


class VaultLocked(Exception):
    pass


class VaultError(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code = code
        self.status = status


class Vault:
    def __init__(self, root: Path):
        self.root = root
        self.meta_path = root / "vault-meta.json"
        self.db_path = root / "vault.db"
        self.blob_dir = root / "blobs"
        self._lock = threading.RLock()
        self._dek: bytearray | None = None
        self._conn: sqlcipher3.Connection | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None
        self._parsed: dict[str, list[ParsedChunk]] = {}
        self._chunk_cache: dict[str, list[dict]] = {}
        self._before_index_commit = None
        self._after_chunk_batch = None

    def status(self) -> dict:
        with self._lock:
            return self._status_unlocked()

    def _status_unlocked(self) -> dict:
        initialized = self.meta_path.is_file()
        unlocked = self._conn is not None and self._dek is not None
        workspaces = 0
        documents = 0
        if unlocked:
            workspaces = self._conn.execute("SELECT count(*) FROM workspaces").fetchone()[0]
            documents = self._conn.execute("SELECT count(*) FROM documents").fetchone()[0]
        elif initialized:
            meta = json.loads(self.meta_path.read_text("utf-8"))
            workspaces = int(meta.get("workspaceCount") or 0)
            documents = int(meta.get("documentCount") or 0)
        return {
            "initialized": initialized,
            "unlocked": unlocked,
            "workspaceCount": workspaces,
            "documentCount": documents,
            "encryptionMode": "sqlcipher-aes256gcm" if initialized else "none",
        }

    def init(self, passphrase: str) -> dict:
        self._require_passphrase(passphrase)
        with self._lock:
            if self.meta_path.is_file():
                raise VaultError("already-initialized", 409)
            self.root.mkdir(parents=True, exist_ok=True)
            self.blob_dir.mkdir(parents=True, exist_ok=True)
            salt = os.urandom(16)
            kek = derive_kek(passphrase, salt)
            dek = new_dek()
            try:
                nonce, wrapped = wrap_dek(kek, dek)
                self._write_meta(salt, nonce, wrapped)
                self._open(dek)
                self._migrate()
                self._seed()
                self._remember_counts()
            finally:
                zeroize(dek)
                kek = b"\x00" * 32
            self._close_locked()
            return self._status_unlocked()

    def unlock(self, passphrase: str) -> dict:
        self._require_passphrase(passphrase)
        with self._lock:
            if not self.meta_path.is_file():
                raise VaultError("not-initialized", 409)
            meta = json.loads(self.meta_path.read_text("utf-8"))
            salt = base64.b64decode(meta["salt"])
            nonce = base64.b64decode(meta["wrapNonce"])
            wrapped = base64.b64decode(meta["wrappedDek"])
            kek = derive_kek(passphrase, salt)
            try:
                dek = unwrap_dek(kek, nonce, wrapped)
            except Exception as exc:
                raise VaultError("bad-passphrase", 401) from exc
            if self._conn is not None and self._dek is not None:
                zeroize(dek)
                return self._status_unlocked()
            try:
                self._open(dek)
                self._conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
                self._migrate()
                self._dek = dek
            except Exception:
                zeroize(dek)
                self._close_locked()
                raise VaultError("unlock-failed", 401)
            return self._status_unlocked()

    def lock(self) -> dict:
        self.stop_worker()
        with self._lock:
            if self._conn is not None:
                self._remember_counts()
            self._close_locked()
            return self._status_unlocked()

    def start_worker(self) -> None:
        with self._lock:
            if self._conn is None:
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._stop.clear()
            self._conn.execute(
                "UPDATE ingest_jobs SET state = 'pending', updated_at = ? WHERE state = 'running'",
                (_now(),),
            )
            self._conn.commit()
            self._worker = threading.Thread(target=self._worker_loop, name="kb-ingest", daemon=True)
            self._worker.start()

    def stop_worker(self) -> None:
        self._stop.set()
        self._wake.set()
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=30)
        self._worker = None

    def _poke(self) -> None:
        self._wake.set()

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.process_one()
            except WorkerInterrupted:
                continue
            except Exception:
                log.exception("ingest step failed")
                worked = True
            if self._stop.is_set():
                return
            if not worked:
                self._wake.wait(IDLE_POLL_S)
                self._wake.clear()

    def _invalidate(self, workspace_id: str | None) -> None:
        if workspace_id is None:
            self._chunk_cache.clear()
        else:
            self._chunk_cache.pop(workspace_id, None)
        _drop_bm25(workspace_id)

    def list_workspaces(self) -> list[dict]:
        with self._lock:
            conn = self._require()
            rows = conn.execute(
                """
                SELECT w.id, w.name, count(d.id)
                FROM workspaces w
                LEFT JOIN documents d ON d.workspace_id = w.id
                GROUP BY w.id
                ORDER BY w.name
                """
            ).fetchall()
            return [{"id": row[0], "name": row[1], "documentCount": row[2]} for row in rows]

    def create_workspace(self, name: str) -> dict:
        clean = " ".join((name or "").split())
        if not clean or len(clean) > 80:
            raise VaultError("bad-workspace-name", 400)
        with self._lock:
            conn = self._require()
            existing = conn.execute("SELECT id FROM workspaces WHERE name = ?", (clean,)).fetchone()
            if existing:
                raise VaultError("workspace-exists", 409)
            workspace_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
                (workspace_id, clean, _now()),
            )
            conn.commit()
            return {"id": workspace_id, "name": clean, "documentCount": 0}

    def add_document(
        self,
        workspace_id: str,
        filename: str,
        raw: bytes,
        chunks: list | None = None,
        document_sha: str | None = None,
    ) -> dict:
        """Store the encrypted original and return. Chunking happens in the worker."""
        del chunks, document_sha
        digest = _sha256(raw)
        with self._lock:
            conn = self._require()
            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
                raise VaultError("unknown-workspace", 404)
            if conn.execute("SELECT 1 FROM blobs WHERE sha256 = ?", (digest,)).fetchone() is None:
                conn.execute(
                    "INSERT INTO blobs (sha256, byte_length, body) VALUES (?, ?, ?)",
                    (digest, len(raw), encrypt_blob(self._dek, raw)),
                )
            existing = conn.execute(
                """
                SELECT id, content_sha256, status, retry_count, chunk_count
                FROM documents WHERE workspace_id = ? AND filename = ?
                """,
                (workspace_id, filename),
            ).fetchone()
            now = _now()
            if existing is not None and existing[1] == digest:
                conn.commit()
                return self._upload_view(existing[0], workspace_id, filename, digest, len(raw), existing[2], existing[3], existing[4], True)
            if existing is None:
                document_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO documents (
                      id, workspace_id, filename, content_sha256, indexed_sha256, byte_length,
                      chunk_count, status, error, retry_count, chunks_done, chunks_total, embed_done,
                      indexed_chunker_version, embedding_model, embedding_version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, 0, 'stored', NULL, 0, 0, 0, 0, NULL, NULL, NULL, ?, ?)
                    """,
                    (document_id, workspace_id, filename, digest, len(raw), now, now),
                )
            else:
                document_id = existing[0]
                previous = existing[1]
                conn.execute("DELETE FROM chunk_stage WHERE document_id = ?", (document_id,))
                conn.execute(
                    """
                    UPDATE documents
                    SET content_sha256 = ?, byte_length = ?, status = 'stored', error = NULL,
                        chunks_done = 0, chunks_total = 0, embed_done = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (digest, len(raw), now, document_id),
                )
                self._drop_blob_if_unused_locked(previous)
            self._enqueue_locked(document_id, now)
            conn.commit()
            self._invalidate(workspace_id)
            self._poke()
            row = conn.execute(
                "SELECT status, retry_count, chunk_count FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            return self._upload_view(document_id, workspace_id, filename, digest, len(raw), row[0], row[1], row[2], False)

    def _upload_view(self, document_id, workspace_id, filename, digest, size, status, retry_count, chunk_count, deduplicated):
        return {
            "id": document_id,
            "filename": filename,
            "workspaceId": workspace_id,
            "docSha256": digest,
            "chunkCount": chunk_count,
            "byteLength": size,
            "status": status,
            "retryCount": retry_count,
            "deduplicated": deduplicated,
        }

    def list_documents(self, workspace_id: str | None) -> list[dict]:
        with self._lock:
            conn = self._require()
            if workspace_id:
                rows = conn.execute(
                    """
                    SELECT id, workspace_id, filename, content_sha256, chunk_count, byte_length, status
                    FROM documents WHERE workspace_id = ? ORDER BY created_at
                    """,
                    (workspace_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, workspace_id, filename, content_sha256, chunk_count, byte_length, status
                    FROM documents ORDER BY created_at
                    """
                ).fetchall()
            return [
                {
                    "id": row[0],
                    "workspaceId": row[1],
                    "filename": row[2],
                    "docSha256": row[3],
                    "chunkCount": row[4],
                    "byteLength": row[5],
                    "status": row[6],
                }
                for row in rows
            ]

    def document_status(self, document_id: str) -> dict:
        with self._lock:
            conn = self._require()
            row = conn.execute(
                """
                SELECT id, workspace_id, filename, content_sha256, indexed_sha256, byte_length,
                       chunk_count, status, error, retry_count, chunks_done, chunks_total, embed_done,
                       indexed_chunker_version, embedding_model, embedding_version
                FROM documents WHERE id = ?
                """,
                (document_id,),
            ).fetchone()
            if row is None:
                raise VaultError("not-found", 404)
            return {
                "id": row[0],
                "workspaceId": row[1],
                "filename": row[2],
                "docSha256": row[3],
                "indexedSha256": row[4],
                "byteLength": row[5],
                "chunkCount": row[6],
                "status": row[7],
                "error": row[8],
                "retryCount": row[9],
                "chunksDone": row[10],
                "chunksTotal": row[11],
                "embedDone": row[12],
                "chunkerVersion": row[13],
                "embeddingModel": row[14],
                "embeddingVersion": row[15],
            }

    def retry_document(self, document_id: str) -> dict:
        with self._lock:
            conn = self._require()
            row = conn.execute("SELECT status, workspace_id FROM documents WHERE id = ?", (document_id,)).fetchone()
            if row is None:
                raise VaultError("not-found", 404)
            if row[0] != "failed":
                raise VaultError("not-failed", 409)
            now = _now()
            conn.execute("DELETE FROM chunk_stage WHERE document_id = ?", (document_id,))
            conn.execute(
                """
                UPDATE documents
                SET status = 'stored', error = NULL, chunks_done = 0, chunks_total = 0, embed_done = 0, updated_at = ?
                WHERE id = ?
                """,
                (now, document_id),
            )
            self._enqueue_locked(document_id, now)
            conn.commit()
            self._invalidate(row[1])
            self._poke()
        return self.document_status(document_id)

    def delete_document(self, document_id: str) -> None:
        with self._lock:
            conn = self._require()
            row = conn.execute(
                "SELECT workspace_id, content_sha256 FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if row is None:
                raise VaultError("not-found", 404)
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
            self._drop_blob_if_unused_locked(row[1])
            conn.commit()
            self._invalidate(row[0])
            self._parsed.pop(row[1], None)

    def blob_count(self) -> int:
        with self._lock:
            conn = self._require()
            return int(conn.execute("SELECT count(*) FROM blobs").fetchone()[0])

    def chunks_for_workspace(self, workspace_id: str) -> list[dict]:
        with self._lock:
            cached = self._chunk_cache.get(workspace_id)
            if cached is not None:
                return cached
            conn = self._require()
            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
                raise VaultError("unknown-workspace", 404)
            rows = conn.execute(
                """
                SELECT c.id, c.document_id, d.filename, c.location, c.text, c.chunk_sha256,
                       c.chunk_index, c.chunker_version, v.embedding, v.embedding_model, v.embedding_version
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                LEFT JOIN vectors v
                  ON v.chunk_id = c.id
                 AND v.embedding_model = ?
                 AND v.embedding_version = ?
                WHERE c.workspace_id = ?
                ORDER BY d.filename, c.chunk_index
                """,
                (embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, workspace_id),
            ).fetchall()
            loaded = [
                {
                    "chunk_id": row[0],
                    "document_id": row[1],
                    "filename": row[2],
                    "location": row[3],
                    "text": row[4],
                    "chunk_sha256": row[5],
                    "chunk_index": row[6],
                    "chunker_version": row[7],
                    "embedding": row[8],
                    "embedding_model": row[9],
                    "embedding_version": row[10],
                }
                for row in rows
            ]
            self._chunk_cache[workspace_id] = loaded
            return loaded

    def reconcile_versions(self) -> int:
        count = 0
        with self._lock:
            self._require()
            while self._reconcile_one_locked():
                count += 1
        if count:
            self._poke()
        return count

    def release_running_jobs(self) -> int:
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "UPDATE ingest_jobs SET state = 'pending', updated_at = ? WHERE state = 'running'",
                (_now(),),
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    def process_available(self) -> int:
        steps = 0
        while steps < 1_000_000:
            try:
                worked = self.process_one()
            except WorkerInterrupted:
                raise
            if not worked:
                return steps
            steps += 1
        raise RuntimeError("ingest did not finish")

    def _index_stored_batch(self) -> bool:
        """Index new documents in one transaction.

        A file that is already partly chunked, or that has more chunks than
        INGEST_BATCH, stays on the single-document path.
        """
        if self._after_chunk_batch is not None:
            return False
        with self._lock:
            if self._conn is None:
                return False
            rows = self._conn.execute(
                """
                SELECT d.id, d.workspace_id, d.filename, d.content_sha256, b.body
                FROM ingest_jobs j
                JOIN documents d ON d.id = j.document_id
                JOIN blobs b ON b.sha256 = d.content_sha256
                WHERE j.state = 'pending' AND d.status = 'stored' AND d.chunks_done = 0
                ORDER BY j.updated_at, j.document_id
                LIMIT ?
                """,
                (INDEX_DOC_BATCH,),
            ).fetchall()
            # Copy ciphertext out of the lock, then decrypt and parse.
            sealed = [(row[0], row[1], row[2], row[3], bytes(row[4])) for row in rows]
            dek = self._dek
        if not sealed:
            return False
        version = ingest_mod.CHUNKER_VERSION
        limit = _batch_size()
        ready: list[tuple] = []
        failed: list[tuple[str, Exception]] = []
        for document_id, _workspace_id, filename, sha, body in sealed:
            try:
                raw = decrypt_blob(dek, body)
                parsed = self._parsed_chunks(sha, version, filename, raw)
            except Exception as exc:
                failed.append((document_id, exc))
                continue
            if not parsed or len(parsed) > limit:
                continue
            ready.append(((document_id, _workspace_id, filename, sha), parsed))
        if not ready and not failed:
            return False
        workspaces: set[str] = set()
        with self._lock:
            conn = self._require()
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            try:
                now = _now()
                changed = 0
                for document_id, exc in failed:
                    if self._fail_pending_locked(document_id, exc, now):
                        changed += 1
                for row, parsed in ready:
                    current = self._doc_locked(row[0])
                    if (
                        current is None
                        or current["status"] != "stored"
                        or current["chunks_done"] != 0
                        or current["content_sha256"] != row[3]
                    ):
                        continue
                    self._write_indexed_locked(current, row[3], version, parsed, now)
                    if self._before_index_commit is not None:
                        self._before_index_commit(conn)
                    workspaces.add(row[1])
                    changed += 1
                if changed == 0:
                    conn.rollback()
                    return False
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            for workspace_id in workspaces:
                self._invalidate(workspace_id)
            for row, _parsed_chunks in ready:
                self._parsed.pop(f"{version}:{row[3]}", None)
        return True

    def _write_indexed_locked(self, doc: dict, sha: str, version: str, parsed: list[ParsedChunk], now: str) -> None:
        conn = self._conn
        conn.execute(
            "DELETE FROM vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = ?)",
            (doc["id"],),
        )
        conn.execute("DELETE FROM chunks WHERE document_id = ?", (doc["id"],))
        conn.executemany(
            """
            INSERT INTO chunks (
              id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, chunker_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    str(uuid.uuid4()),
                    doc["id"],
                    doc["workspace_id"],
                    chunk.chunk_index,
                    chunk.location,
                    chunk.text,
                    chunk.chunk_sha256,
                    version,
                )
                for chunk in parsed
            ],
        )
        conn.execute("DELETE FROM chunk_stage WHERE document_id = ?", (doc["id"],))
        conn.execute(
            """
            UPDATE documents
            SET status = 'indexed', indexed_sha256 = ?, indexed_chunker_version = ?,
                chunk_count = ?, chunks_done = ?, chunks_total = ?, embed_done = 0,
                embedding_model = NULL, embedding_version = NULL, error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (sha, version, len(parsed), len(parsed), len(parsed), now, doc["id"]),
        )
        state = "pending" if self._embed_wanted() else "done"
        conn.execute(
            """
            UPDATE ingest_jobs
            SET state = ?, error = NULL, attempts = attempts + 1, updated_at = ?
            WHERE document_id = ? AND state = 'pending'
            """,
            (state, now, doc["id"]),
        )

    def _fail_pending_locked(self, document_id: str, exc: Exception, now: str) -> bool:
        code = _fail_code(exc)
        current = self._doc_locked(document_id)
        if current is None or current["status"] != "stored":
            return False
        self._conn.execute(
            """
            UPDATE documents
            SET status = 'failed', error = ?, retry_count = retry_count + 1, updated_at = ?
            WHERE id = ? AND status = 'stored'
            """,
            (code, now, document_id),
        )
        self._conn.execute(
            """
            UPDATE ingest_jobs
            SET state = 'failed', error = ?, attempts = attempts + 1, updated_at = ?
            WHERE document_id = ? AND state = 'pending'
            """,
            (code, now, document_id),
        )
        log.info("ingest failed id=%s error=%s", document_id, code)
        return True

    def process_one(self) -> bool:
        if self._stop.is_set() and self._worker is not None and threading.current_thread() is self._worker:
            return False
        with self._lock:
            if self._conn is None:
                return False
            if self._reconcile_one_locked():
                return True
            if self._enqueue_embed_locked():
                return True
        if self._index_stored_batch():
            return True
        with self._lock:
            if self._conn is None:
                return False
            document_id = self._claim_locked()
            if document_id is None:
                return False
        try:
            finished = self._step(document_id)
        except WorkerInterrupted:
            with self._lock:
                self._release_locked(document_id, done=False)
            raise
        except Exception as exc:
            with self._lock:
                self._fail_locked(document_id, exc)
            return True
        with self._lock:
            self._release_locked(document_id, done=finished)
        return True

    def _step(self, document_id: str) -> bool:
        with self._lock:
            doc = self._doc_locked(document_id)
            if doc is None:
                return True
            status = doc["status"]
            if status == "failed":
                return True
            if status == "embedded":
                return True
            if status == "chunked":
                return self._swap_locked(doc)
            if status == "indexed":
                indexed = doc
            else:
                indexed = None
                sha = doc["content_sha256"]
                filename = doc["filename"]
                done = doc["chunks_done"]
                raw = self._plaintext_locked(sha)
        if indexed is not None:
            return self._embed_batch(indexed)
        version = ingest_mod.CHUNKER_VERSION
        parsed = self._parsed_chunks(sha, version, filename, raw)
        with self._lock:
            current = self._doc_locked(document_id)
            if current is None or current["content_sha256"] != sha or current["status"] != "stored":
                return False
            self._write_batch_locked(current, sha, version, parsed)
            updated = self._doc_locked(document_id)
            progressed = updated is not None and updated["chunks_done"] != done
            hook = self._after_chunk_batch
        if hook is not None and progressed:
            hook(updated["chunks_done"])
        return False

    def _parsed_chunks(self, sha: str, version: str, filename: str, raw: bytes) -> list[ParsedChunk]:
        key = f"{version}:{sha}"
        cached = self._parsed.get(key)
        if cached is None:
            _digest, cached = ingest_mod.parse_upload(filename, raw)
            self._parsed[key] = cached
        return cached

    def _write_batch_locked(self, doc: dict, sha: str, version: str, parsed: list[ParsedChunk]) -> None:
        conn = self._conn
        staged = conn.execute(
            """
            SELECT chunker_version, count(*)
            FROM chunk_stage WHERE document_id = ? AND content_sha256 = ?
            """,
            (doc["id"], sha),
        ).fetchone()
        done = int(doc["chunks_done"])
        stage_count = int(staged[1]) if staged and staged[1] else 0
        if stage_count != done or (stage_count and staged[0] != version):
            conn.execute(
                "DELETE FROM chunk_stage WHERE document_id = ? AND content_sha256 = ?",
                (doc["id"], sha),
            )
            done = 0
        total = len(parsed)
        if done > total:
            done = 0
        end = min(total, done + _batch_size())
        for chunk in parsed[done:end]:
            conn.execute(
                """
                INSERT OR REPLACE INTO chunk_stage (
                  document_id, content_sha256, chunk_index, location, text, chunk_sha256, chunker_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (doc["id"], sha, chunk.chunk_index, chunk.location, chunk.text, chunk.chunk_sha256, version),
            )
        status = "chunked" if end == total and total > 0 else "stored"
        conn.execute(
            """
            UPDATE documents
            SET chunks_done = ?, chunks_total = ?, status = ?, updated_at = ?
            WHERE id = ? AND content_sha256 = ?
            """,
            (end, total, status, _now(), doc["id"], sha),
        )
        conn.commit()

    def _swap_locked(self, doc: dict) -> bool:
        conn = self._conn
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = self._doc_locked(doc["id"])
            if current is None or current["status"] != "chunked":
                conn.rollback()
                return False
            sha = current["content_sha256"]
            version = ingest_mod.CHUNKER_VERSION
            staged = conn.execute(
                """
                SELECT chunk_index, location, text, chunk_sha256, chunker_version
                FROM chunk_stage
                WHERE document_id = ? AND content_sha256 = ?
                ORDER BY chunk_index
                """,
                (doc["id"], sha),
            ).fetchall()
            if not staged or any(row[4] != version for row in staged):
                conn.rollback()
                self._conn.execute("DELETE FROM chunk_stage WHERE document_id = ?", (doc["id"],))
                self._conn.execute(
                    """
                    UPDATE documents
                    SET status = 'stored', chunks_done = 0, chunks_total = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (_now(), doc["id"]),
                )
                self._conn.commit()
                return False
            conn.execute(
                "DELETE FROM vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = ?)",
                (doc["id"],),
            )
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (doc["id"],))
            for row in staged:
                conn.execute(
                    """
                    INSERT INTO chunks (
                      id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, chunker_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(uuid.uuid4()), doc["id"], current["workspace_id"], row[0], row[1], row[2], row[3], row[4]),
                )
            conn.execute(
                "DELETE FROM chunk_stage WHERE document_id = ? AND content_sha256 = ?",
                (doc["id"], sha),
            )
            conn.execute(
                """
                UPDATE documents
                SET status = 'indexed', indexed_sha256 = ?, indexed_chunker_version = ?,
                    chunk_count = ?, chunks_done = ?, chunks_total = ?, embed_done = 0,
                    embedding_model = NULL, embedding_version = NULL, error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (sha, version, len(staged), len(staged), len(staged), _now(), doc["id"]),
            )
            if self._before_index_commit is not None:
                self._before_index_commit(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        self._invalidate(doc["workspace_id"])
        self._parsed.pop(f"{ingest_mod.CHUNKER_VERSION}:{doc['content_sha256']}", None)
        return not self._embed_wanted()

    def _embed_batch(self, doc: dict) -> bool:
        if not self._embed_wanted():
            return True
        with self._lock:
            conn = self._conn
            rows = conn.execute(
                """
                SELECT c.id, c.text
                FROM chunks c
                LEFT JOIN vectors v
                  ON v.chunk_id = c.id AND v.embedding_model = ? AND v.embedding_version = ?
                WHERE c.document_id = ? AND v.chunk_id IS NULL
                ORDER BY c.chunk_index
                LIMIT ?
                """,
                (embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, doc["id"], _batch_size()),
            ).fetchall()
            if not rows:
                self._mark_embedded_locked(doc["id"])
                return True
            texts = [row[1] for row in rows]
            sha = doc["content_sha256"]
        vectors = embed_passages(texts)
        with self._lock:
            conn = self._conn
            current = self._doc_locked(doc["id"])
            if current is None or current["content_sha256"] != sha or current["status"] != "indexed":
                return False
            for (chunk_id, _text), vector in zip(rows, vectors):
                if len(vector) != VECTOR_DIM * 4:
                    continue
                conn.execute(
                    """
                    INSERT INTO vectors (chunk_id, embedding_model, embedding_version, embedding)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                      embedding_model = excluded.embedding_model,
                      embedding_version = excluded.embedding_version,
                      embedding = excluded.embedding
                    """,
                    (chunk_id, embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, vector),
                )
            done = conn.execute(
                """
                SELECT count(*) FROM vectors v
                JOIN chunks c ON c.id = v.chunk_id
                WHERE c.document_id = ? AND v.embedding_model = ? AND v.embedding_version = ?
                """,
                (doc["id"], embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION),
            ).fetchone()[0]
            total = conn.execute("SELECT count(*) FROM chunks WHERE document_id = ?", (doc["id"],)).fetchone()[0]
            conn.execute(
                "UPDATE documents SET embed_done = ?, updated_at = ? WHERE id = ?",
                (done, _now(), doc["id"]),
            )
            conn.commit()
            self._invalidate(doc["workspace_id"])
            if done >= total and total > 0:
                self._mark_embedded_locked(doc["id"])
                return True
            return False

    def _mark_embedded_locked(self, document_id: str) -> None:
        self._conn.execute(
            """
            UPDATE documents
            SET status = 'embedded', embedding_model = ?, embedding_version = ?,
                embed_done = chunk_count, updated_at = ?
            WHERE id = ? AND status = 'indexed'
            """,
            (embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, _now(), document_id),
        )
        self._conn.commit()

    def _embed_wanted(self) -> bool:
        return embeddings_enabled() and model_available()

    def _reindex_embeddings(self) -> None:
        """Fill missing vectors for the current model. Used by the offline reindex check."""
        with self._lock:
            if self._conn is None or not self._embed_wanted():
                return
            rows = self._conn.execute(
                """
                SELECT c.id, c.text, c.document_id
                FROM chunks c
                LEFT JOIN vectors v
                  ON v.chunk_id = c.id AND v.embedding_model = ? AND v.embedding_version = ?
                WHERE v.chunk_id IS NULL
                """,
                (embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION),
            ).fetchall()
            if not rows:
                return
            vectors = embed_passages([row[1] for row in rows])
            seen: set[str] = set()
            for (chunk_id, _text, document_id), vector in zip(rows, vectors):
                if len(vector) != VECTOR_DIM * 4:
                    continue
                self._conn.execute(
                    """
                    INSERT INTO vectors (chunk_id, embedding_model, embedding_version, embedding)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                      embedding_model = excluded.embedding_model,
                      embedding_version = excluded.embedding_version,
                      embedding = excluded.embedding
                    """,
                    (chunk_id, embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, vector),
                )
                seen.add(document_id)
            for document_id in seen:
                missing = self._conn.execute(
                    """
                    SELECT count(*) FROM chunks c
                    LEFT JOIN vectors v
                      ON v.chunk_id = c.id AND v.embedding_model = ? AND v.embedding_version = ?
                    WHERE c.document_id = ? AND v.chunk_id IS NULL
                    """,
                    (embed_mod.MODEL_NAME, embed_mod.EMBEDDING_VERSION, document_id),
                ).fetchone()[0]
                if missing == 0:
                    self._mark_embedded_locked(document_id)
            self._conn.commit()
            self._invalidate(None)

    def _enqueue_embed_locked(self) -> bool:
        if not self._embed_wanted():
            return False
        row = self._conn.execute(
            """
            SELECT d.id
            FROM documents d
            WHERE d.status = 'indexed'
              AND NOT EXISTS (
                SELECT 1 FROM ingest_jobs j
                WHERE j.document_id = d.id AND j.state IN ('pending', 'running')
              )
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return False
        self._enqueue_locked(row[0], _now())
        self._conn.commit()
        return True

    def _reconcile_one_locked(self) -> bool:
        version = ingest_mod.CHUNKER_VERSION
        model = embed_mod.MODEL_NAME
        embed_version = embed_mod.EMBEDDING_VERSION
        row = self._conn.execute(
            """
            SELECT id, workspace_id FROM documents
            WHERE status != 'failed' AND (
              (indexed_chunker_version IS NOT NULL AND indexed_chunker_version != ?)
              OR (
                status = 'embedded' AND (
                  embedding_model IS NULL OR embedding_model != ?
                  OR embedding_version IS NULL OR embedding_version != ?
                )
              )
            )
            LIMIT 1
            """,
            (version, model, embed_version),
        ).fetchone()
        if row is None:
            return False
        now = _now()
        self._conn.execute("DELETE FROM chunk_stage WHERE document_id = ?", (row[0],))
        self._conn.execute(
            """
            UPDATE documents
            SET status = 'stored', error = NULL, chunks_done = 0, chunks_total = 0, embed_done = 0,
                indexed_chunker_version = NULL, embedding_model = NULL, embedding_version = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (now, row[0]),
        )
        self._enqueue_locked(row[0], now)
        self._conn.commit()
        self._invalidate(row[1])
        return True

    def _claim_locked(self) -> str | None:
        row = self._conn.execute(
            """
            SELECT document_id FROM ingest_jobs
            WHERE state = 'pending'
            ORDER BY updated_at, document_id
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        cursor = self._conn.execute(
            """
            UPDATE ingest_jobs
            SET state = 'running', attempts = attempts + 1, updated_at = ?
            WHERE document_id = ? AND state = 'pending'
            """,
            (_now(), row[0]),
        )
        self._conn.commit()
        if cursor.rowcount != 1:
            return None
        return row[0]

    def _release_locked(self, document_id: str, done: bool) -> None:
        state = "done" if done else "pending"
        self._conn.execute(
            """
            UPDATE ingest_jobs SET state = ?, error = NULL, updated_at = ?
            WHERE document_id = ? AND state = 'running'
            """,
            (state, _now(), document_id),
        )
        self._conn.commit()

    def _fail_locked(self, document_id: str, exc: Exception) -> None:
        code = _fail_code(exc)
        now = _now()
        current = self._doc_locked(document_id)
        if current is None:
            return
        self._conn.execute(
            """
            UPDATE documents
            SET status = 'failed', error = ?, retry_count = retry_count + 1, updated_at = ?
            WHERE id = ?
            """,
            (code, now, document_id),
        )
        self._conn.execute(
            """
            UPDATE ingest_jobs SET state = 'failed', error = ?, updated_at = ?
            WHERE document_id = ? AND state = 'running'
            """,
            (code, now, document_id),
        )
        self._conn.commit()
        log.info("ingest failed id=%s error=%s", document_id, code)

    def _enqueue_locked(self, document_id: str, now: str) -> None:
        self._conn.execute(
            """
            INSERT INTO ingest_jobs (document_id, state, error, attempts, updated_at)
            VALUES (?, 'pending', NULL, 0, ?)
            ON CONFLICT(document_id) DO UPDATE SET
              state = 'pending', error = NULL, updated_at = excluded.updated_at
            """,
            (document_id, now),
        )

    def _doc_locked(self, document_id: str) -> dict | None:
        row = self._conn.execute(
            """
            SELECT id, workspace_id, filename, content_sha256, status, chunks_done, chunks_total, chunk_count
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "workspace_id": row[1],
            "filename": row[2],
            "content_sha256": row[3],
            "status": row[4],
            "chunks_done": row[5],
            "chunks_total": row[6],
            "chunk_count": row[7],
        }

    def _plaintext_locked(self, sha: str) -> bytes:
        row = self._conn.execute("SELECT body FROM blobs WHERE sha256 = ?", (sha,)).fetchone()
        if row is None:
            raise VaultError("missing-original", 500)
        return decrypt_blob(self._dek, row[0])

    def _drop_blob_if_unused_locked(self, sha: str) -> None:
        if not sha:
            return
        used = self._conn.execute(
            "SELECT 1 FROM documents WHERE content_sha256 = ? LIMIT 1",
            (sha,),
        ).fetchone()
        if used is None:
            self._conn.execute("DELETE FROM blobs WHERE sha256 = ?", (sha,))
            self._parsed.pop(sha, None)

    def _require(self) -> sqlcipher3.Connection:
        if self._conn is None or self._dek is None:
            raise VaultLocked()
        return self._conn

    def _require_passphrase(self, passphrase: str) -> None:
        if not isinstance(passphrase, str) or len(passphrase) < 8 or len(passphrase) > 200:
            raise VaultError("bad-passphrase", 400)

    def _remember_counts(self) -> None:
        # Init and lock only. Counting documents on every upload walked the table once per file.
        if self._conn is None or not self.meta_path.is_file():
            return
        meta = json.loads(self.meta_path.read_text("utf-8"))
        meta["workspaceCount"] = self._conn.execute("SELECT count(*) FROM workspaces").fetchone()[0]
        meta["documentCount"] = self._conn.execute("SELECT count(*) FROM documents").fetchone()[0]
        temporary = self.meta_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(meta, indent=2) + "\n", "utf-8")
        temporary.replace(self.meta_path)

    def _write_meta(self, salt: bytes, nonce: bytes, wrapped: bytes) -> None:
        payload = {
            "version": 1,
            "kdf": "argon2id",
            "timeCost": 2,
            "memoryCost": 65536,
            "parallelism": 1,
            "salt": base64.b64encode(salt).decode("ascii"),
            "wrapNonce": base64.b64encode(nonce).decode("ascii"),
            "wrappedDek": base64.b64encode(wrapped).decode("ascii"),
        }
        temporary = self.meta_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, indent=2) + "\n", "utf-8")
        temporary.replace(self.meta_path)

    def _open(self, dek: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlcipher3.connect(str(self.db_path), check_same_thread=False)
        conn.execute(f"PRAGMA key = \"x'{bytes(dek).hex()}'\"")
        conn.execute("PRAGMA cipher_memory_security = ON")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA journal_mode = WAL")
        # Default cache is 2MB. Past about 4,000 documents each commit slowed down.
        conn.execute("PRAGMA cache_size = -65536")
        self._conn = conn

    def _migrate(self) -> None:
        conn = self._conn
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
        ).fetchone()
        if exists is None:
            self._create_schema()
            return
        columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
        if "status" in columns and "content_sha256" in columns:
            self._create_schema()
            return
        self._rebuild_locked()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS workspaces (
              id TEXT PRIMARY KEY,
              name TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS blobs (
              sha256 TEXT PRIMARY KEY,
              byte_length INTEGER NOT NULL,
              body BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS documents (
              id TEXT PRIMARY KEY,
              workspace_id TEXT NOT NULL,
              filename TEXT NOT NULL,
              content_sha256 TEXT NOT NULL,
              indexed_sha256 TEXT,
              byte_length INTEGER NOT NULL,
              chunk_count INTEGER NOT NULL DEFAULT 0,
              status TEXT NOT NULL,
              error TEXT,
              retry_count INTEGER NOT NULL DEFAULT 0,
              chunks_done INTEGER NOT NULL DEFAULT 0,
              chunks_total INTEGER NOT NULL DEFAULT 0,
              embed_done INTEGER NOT NULL DEFAULT 0,
              indexed_chunker_version TEXT,
              embedding_model TEXT,
              embedding_version TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              UNIQUE (workspace_id, filename)
            );
            CREATE TABLE IF NOT EXISTS chunks (
              id TEXT PRIMARY KEY,
              document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
              workspace_id TEXT NOT NULL,
              chunk_index INTEGER NOT NULL,
              location TEXT NOT NULL,
              text TEXT NOT NULL,
              chunk_sha256 TEXT NOT NULL,
              chunker_version TEXT NOT NULL,
              UNIQUE (document_id, chunk_index)
            );
            CREATE TABLE IF NOT EXISTS vectors (
              chunk_id TEXT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
              embedding_model TEXT NOT NULL,
              embedding_version TEXT NOT NULL,
              embedding BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunk_stage (
              document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
              content_sha256 TEXT NOT NULL,
              chunk_index INTEGER NOT NULL,
              location TEXT NOT NULL,
              text TEXT NOT NULL,
              chunk_sha256 TEXT NOT NULL,
              chunker_version TEXT NOT NULL,
              PRIMARY KEY (document_id, content_sha256, chunk_index)
            );
            CREATE TABLE IF NOT EXISTS ingest_jobs (
              document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
              state TEXT NOT NULL,
              error TEXT,
              attempts INTEGER NOT NULL DEFAULT 0,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chunks_workspace ON chunks(workspace_id);
            CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id);
            """
        )
        self._conn.commit()

    def _rebuild_locked(self) -> None:
        conn = self._conn
        conn.execute("PRAGMA foreign_keys = OFF")
        chunk_cols = {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}
        embedding_sql = "embedding" if "embedding" in chunk_cols else "NULL"
        old_docs = conn.execute(
            """
            SELECT id, workspace_id, filename, doc_sha256, byte_length, chunk_count, created_at
            FROM documents
            """
        ).fetchall()
        old_chunks = conn.execute(
            f"""
            SELECT id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, {embedding_sql}
            FROM chunks
            """
        ).fetchall()
        conn.execute("ALTER TABLE documents RENAME TO documents_v1")
        conn.execute("ALTER TABLE chunks RENAME TO chunks_v1")
        self._create_schema()
        version = ingest_mod.CHUNKER_VERSION
        model = embed_mod.MODEL_NAME
        embed_version = embed_mod.EMBEDDING_VERSION
        for doc in old_docs:
            raw = self._legacy_plaintext(doc[0])
            sha = _sha256(raw) if raw is not None else doc[3]
            if raw is not None and conn.execute("SELECT 1 FROM blobs WHERE sha256 = ?", (sha,)).fetchone() is None:
                conn.execute(
                    "INSERT INTO blobs (sha256, byte_length, body) VALUES (?, ?, ?)",
                    (sha, len(raw), encrypt_blob(self._dek, raw)),
                )
            conn.execute(
                """
                INSERT OR IGNORE INTO documents (
                  id, workspace_id, filename, content_sha256, indexed_sha256, byte_length,
                  chunk_count, status, error, retry_count, chunks_done, chunks_total, embed_done,
                  indexed_chunker_version, embedding_model, embedding_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'indexed', NULL, 0, ?, ?, 0, ?, NULL, NULL, ?, ?)
                """,
                (doc[0], doc[1], doc[2], sha, sha, doc[4], doc[5], doc[5], doc[5], version, doc[6], doc[6]),
            )
        for chunk in old_chunks:
            conn.execute(
                """
                INSERT OR IGNORE INTO chunks (
                  id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, chunker_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (chunk[0], chunk[1], chunk[2], chunk[3], chunk[4], chunk[5], chunk[6], version),
            )
            if chunk[7]:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO vectors (chunk_id, embedding_model, embedding_version, embedding)
                    VALUES (?, ?, ?, ?)
                    """,
                    (chunk[0], model, embed_version, chunk[7]),
                )
        conn.execute("DROP TABLE chunks_v1")
        conn.execute("DROP TABLE documents_v1")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()

    def _legacy_plaintext(self, document_id: str) -> bytes | None:
        path = self.blob_dir / f"{document_id}.bin"
        if not path.is_file() or self._dek is None:
            return None
        try:
            raw = decrypt_blob(self._dek, path.read_bytes())
        except Exception:
            return None
        path.unlink()
        return raw

    def _seed(self) -> None:
        for workspace_id, name in DEFAULT_WORKSPACES:
            self._conn.execute(
                "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
                (workspace_id, name, _now()),
            )
        self._conn.commit()

    def _close_locked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        zeroize(self._dek)
        self._dek = None
        self._parsed.clear()
        self._chunk_cache.clear()
        drop_bm25_cache()
