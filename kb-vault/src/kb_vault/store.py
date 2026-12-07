"""SQLCipher vault. The DEK lives only in this process, and only while unlocked."""

from __future__ import annotations

import base64
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import sqlcipher3

from .crypto import derive_kek, encrypt_blob, new_dek, unwrap_dek, wrap_dek, zeroize
from .embed import VECTOR_DIM, embed_passages, embeddings_enabled, model_available
from .ingest import ParsedChunk
from .retrieve import drop_bm25_cache, invalidate_bm25

DEFAULT_WORKSPACES = (
    ("general", "General"),
    ("legal", "Legal"),
    ("finance", "Finance"),
)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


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
                self._reindex_embeddings()
            except Exception:
                zeroize(dek)
                self._close_locked()
                raise VaultError("unlock-failed", 401)
            return self._status_unlocked()

    def lock(self) -> dict:
        with self._lock:
            self._close_locked()
            return self._status_unlocked()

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

    def add_document(self, workspace_id: str, filename: str, raw: bytes, chunks: list[ParsedChunk], document_sha: str) -> dict:
        with self._lock:
            conn = self._require()
            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
                raise VaultError("unknown-workspace", 404)
            document_id = str(uuid.uuid4())
            vectors: list[bytes | None] = [None] * len(chunks)
            if embeddings_enabled() and model_available() and chunks:
                vectors = embed_passages([chunk.text for chunk in chunks])
            blob = encrypt_blob(self._dek, raw)
            self.blob_dir.mkdir(parents=True, exist_ok=True)
            blob_path = self.blob_dir / f"{document_id}.bin"
            blob_path.write_bytes(blob)
            try:
                self._insert_document(conn, document_id, workspace_id, filename, document_sha, raw, chunks, vectors)
            except Exception:
                conn.rollback()
                if blob_path.exists():
                    blob_path.unlink()
                raise
            self._remember_counts()
            invalidate_bm25(workspace_id)
            return {
                "id": document_id,
                "filename": filename,
                "workspaceId": workspace_id,
                "docSha256": document_sha,
                "chunkCount": len(chunks),
                "byteLength": len(raw),
            }

    def _insert_document(self, conn, document_id, workspace_id, filename, document_sha, raw, chunks, vectors) -> None:
        conn.execute(
            """
            INSERT INTO documents
              (id, workspace_id, filename, doc_sha256, byte_length, chunk_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (document_id, workspace_id, filename, document_sha, len(raw), len(chunks), _now()),
        )
        for chunk, vector in zip(chunks, vectors):
            chunk_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO chunks
                  (id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, embedding)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk_id,
                    document_id,
                    workspace_id,
                    chunk.chunk_index,
                    chunk.location,
                    chunk.text,
                    chunk.chunk_sha256,
                    vector,
                ),
            )
        conn.commit()

    def list_documents(self, workspace_id: str | None) -> list[dict]:
        with self._lock:
            conn = self._require()
            if workspace_id:
                rows = conn.execute(
                    """
                    SELECT id, workspace_id, filename, doc_sha256, chunk_count, byte_length
                    FROM documents WHERE workspace_id = ? ORDER BY created_at
                    """,
                    (workspace_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, workspace_id, filename, doc_sha256, chunk_count, byte_length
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
                }
                for row in rows
            ]

    def delete_document(self, document_id: str) -> None:
        with self._lock:
            conn = self._require()
            row = conn.execute("SELECT workspace_id FROM documents WHERE id = ?", (document_id,)).fetchone()
            if row is None:
                raise VaultError("not-found", 404)
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
            conn.commit()
            self._remember_counts()
            invalidate_bm25(row[0])
            blob = self.blob_dir / f"{document_id}.bin"
            if blob.exists():
                blob.unlink()

    def chunks_for_workspace(self, workspace_id: str) -> list[dict]:
        with self._lock:
            conn = self._require()
            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
                raise VaultError("unknown-workspace", 404)
            rows = conn.execute(
                """
                SELECT c.id, c.document_id, d.filename, c.location, c.text, c.chunk_sha256, c.embedding
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.workspace_id = ?
                ORDER BY d.filename, c.chunk_index
                """,
                (workspace_id,),
            ).fetchall()
            return [
                {
                    "chunk_id": row[0],
                    "document_id": row[1],
                    "filename": row[2],
                    "location": row[3],
                    "text": row[4],
                    "chunk_sha256": row[5],
                    "embedding": row[6],
                }
                for row in rows
            ]

    def _require(self) -> sqlcipher3.Connection:
        if self._conn is None or self._dek is None:
            raise VaultLocked()
        return self._conn

    def _require_passphrase(self, passphrase: str) -> None:
        if not isinstance(passphrase, str) or len(passphrase) < 8 or len(passphrase) > 200:
            raise VaultError("bad-passphrase", 400)

    def _remember_counts(self) -> None:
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
        # FastAPI runs each request on a worker thread. The vault lock serializes use.
        conn = sqlcipher3.connect(str(self.db_path), check_same_thread=False)
        conn.execute(f"PRAGMA key = \"x'{bytes(dek).hex()}'\"")
        conn.execute("PRAGMA cipher_memory_security = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA journal_mode = DELETE")
        self._conn = conn

    def _migrate(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS workspaces (
              id TEXT PRIMARY KEY,
              name TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS documents (
              id TEXT PRIMARY KEY,
              workspace_id TEXT NOT NULL,
              filename TEXT NOT NULL,
              doc_sha256 TEXT NOT NULL,
              byte_length INTEGER NOT NULL,
              chunk_count INTEGER NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunks (
              id TEXT PRIMARY KEY,
              document_id TEXT NOT NULL,
              workspace_id TEXT NOT NULL,
              chunk_index INTEGER NOT NULL,
              location TEXT NOT NULL,
              text TEXT NOT NULL,
              chunk_sha256 TEXT NOT NULL,
              embedding BLOB
            );
            """
        )
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(chunks)")}
        if "embedding" not in columns:
            self._conn.execute("ALTER TABLE chunks ADD COLUMN embedding BLOB")
        self._conn.commit()

    def _reindex_embeddings(self) -> None:
        if not embeddings_enabled() or not model_available() or self._conn is None:
            return
        try:
            rows = self._conn.execute("SELECT id, text FROM chunks WHERE embedding IS NULL").fetchall()
            if not rows:
                return
            vectors = embed_passages([row[1] for row in rows])
            for (chunk_id, _text), vector in zip(rows, vectors):
                if len(vector) != VECTOR_DIM * 4:
                    continue
                self._conn.execute("UPDATE chunks SET embedding = ? WHERE id = ?", (vector, chunk_id))
            self._conn.commit()
            invalidate_bm25(None)
        except Exception:
            self._conn.rollback()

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
        drop_bm25_cache()
