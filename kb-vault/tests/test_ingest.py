"""Staged ingestion: store first, then chunk, index, and embed."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"

from kb_vault import embed as embed_mod  # noqa: E402
from kb_vault import ingest as ingest_mod  # noqa: E402
from kb_vault.retrieve import rank_chunks  # noqa: E402
from kb_vault.store import Vault, WorkerInterrupted  # noqa: E402

PASSPHRASE = "vault-demo-passphrase"


def _open() -> tuple[tempfile.TemporaryDirectory, Vault]:
    tmp = tempfile.TemporaryDirectory()
    vault = Vault(Path(tmp.name))
    vault.init(PASSPHRASE)
    vault.unlock(PASSPHRASE)
    return tmp, vault


def _axis(index: int) -> bytes:
    row = np.zeros(384, dtype=np.float32)
    row[index] = 1.0
    return row.tobytes()


class IngestPipelineTests(unittest.TestCase):
    def test_upload_returns_before_chunks_exist(self) -> None:
        tmp, vault = _open()
        try:
            stored = vault.add_document("general", "note.txt", b"Guests RSVP from the event page.\n")
            self.assertEqual(stored["status"], "stored")
            self.assertFalse(stored["deduplicated"])
            self.assertEqual(vault.chunks_for_workspace("general"), [])
            vault.process_available()
            rows = vault.chunks_for_workspace("general")
            self.assertTrue(rows)
            self.assertIn(vault.document_status(stored["id"])["status"], {"indexed", "embedded"})
            vault.lock()
        finally:
            tmp.cleanup()

    def test_enqueue_wakes_the_worker(self) -> None:
        tmp, vault = _open()
        try:
            vault.start_worker()
            time.sleep(0.05)
            started = time.perf_counter()
            stored = vault.add_document("general", "note.txt", b"Guests RSVP from the event page.\n")
            status = "stored"
            while time.perf_counter() - started < 0.15:
                status = vault.document_status(stored["id"])["status"]
                if status in {"indexed", "embedded"}:
                    break
                time.sleep(0.005)
            self.assertIn(status, {"indexed", "embedded"})
            self.assertLess(time.perf_counter() - started, 0.15)
        finally:
            vault.stop_worker()
            vault.lock()
            tmp.cleanup()

    def test_one_call_indexes_many_stored_documents(self) -> None:
        tmp, vault = _open()
        try:
            for index in range(10):
                vault.add_document(
                    "general",
                    f"n{index}.txt",
                    f"Retention clause number {index} stays in force.\n".encode(),
                )
            self.assertTrue(vault.process_one())
            done = [
                item
                for item in vault.list_documents("general")
                if item["status"] in {"indexed", "embedded"}
            ]
            self.assertEqual(len(done), 10)
            self.assertEqual(vault._conn.execute("SELECT count(*) FROM chunk_stage").fetchone()[0], 0)
        finally:
            vault.lock()
            tmp.cleanup()

    def test_identical_bytes_are_stored_once(self) -> None:
        tmp, vault = _open()
        try:
            raw = b"The retention clause names the same mailbox.\n"
            first = vault.add_document("general", "a.txt", raw)
            second = vault.add_document("general", "a.txt", raw)
            self.assertEqual(first["id"], second["id"])
            self.assertTrue(second["deduplicated"])
            self.assertEqual(vault.blob_count(), 1)
            other = vault.add_document("general", "b.txt", raw)
            self.assertNotEqual(other["id"], first["id"])
            self.assertEqual(vault.blob_count(), 1)
            vault.process_available()
            self.assertEqual(len(vault.list_documents("general")), 2)
            vault.lock()
        finally:
            tmp.cleanup()

    def test_crash_resumes_from_the_last_committed_batch(self) -> None:
        tmp, vault = _open()
        previous = os.environ.get("INGEST_BATCH")
        os.environ["INGEST_BATCH"] = "1"
        try:
            raw = ("Guests RSVP from the event page. " * 80).encode()
            stored = vault.add_document("general", "long.txt", raw)

            def stop_after_first(done: int) -> None:
                if done >= 1:
                    raise WorkerInterrupted()

            vault._after_chunk_batch = stop_after_first
            with self.assertRaises(WorkerInterrupted):
                vault.process_available()
            status = vault.document_status(stored["id"])
            self.assertEqual(status["status"], "stored")
            self.assertGreaterEqual(status["chunksDone"], 1)
            self.assertGreater(status["chunksTotal"], status["chunksDone"])
            vault._conn.execute(
                "UPDATE ingest_jobs SET state = 'running' WHERE document_id = ?",
                (stored["id"],),
            )
            vault._conn.commit()
            root = vault.root
            vault.lock()

            resumed = Vault(root)
            resumed.unlock(PASSPHRASE)
            self.assertGreaterEqual(resumed.release_running_jobs(), 1)
            resumed.process_available()
            status = resumed.document_status(stored["id"])
            self.assertIn(status["status"], {"indexed", "embedded"})
            rows = resumed.chunks_for_workspace("general")
            indexes = [row["chunk_index"] for row in rows]
            self.assertEqual(indexes, list(range(len(rows))))
            _digest, parsed = ingest_mod.parse_upload("long.txt", raw)
            self.assertEqual([row["text"] for row in rows], [chunk.text for chunk in parsed])
            resumed.lock()
        finally:
            if previous is None:
                os.environ.pop("INGEST_BATCH", None)
            else:
                os.environ["INGEST_BATCH"] = previous
            tmp.cleanup()

    def test_replace_swaps_chunks_in_one_transaction(self) -> None:
        tmp, vault = _open()
        try:
            first = vault.add_document("general", "policy.txt", b"Alpha policy retention clause stays in force.\n")
            vault.process_available()
            self.assertIn("Alpha", vault.chunks_for_workspace("general")[0]["text"])
            replaced = vault.add_document("general", "policy.txt", b"Beta policy travel stipend is paid monthly.\n")
            self.assertEqual(replaced["id"], first["id"])
            self.assertFalse(replaced["deduplicated"])
            self.assertIn("Alpha", vault.chunks_for_workspace("general")[0]["text"])

            def abort(conn) -> None:
                texts = [
                    row[0]
                    for row in conn.execute(
                        """
                        SELECT c.text FROM chunks c
                        JOIN documents d ON d.id = c.document_id
                        WHERE d.filename = 'policy.txt'
                        """
                    )
                ]
                self.assertTrue(texts)
                self.assertTrue(all("Beta" in text for text in texts))
                self.assertTrue(all("Alpha" not in text for text in texts))
                raise WorkerInterrupted()

            vault._before_index_commit = abort
            with self.assertRaises(WorkerInterrupted):
                vault.process_available()
            self.assertIn("Alpha", vault.chunks_for_workspace("general")[0]["text"])
            self.assertNotIn("Beta", vault.chunks_for_workspace("general")[0]["text"])
            vault._before_index_commit = None
            vault.process_available()
            texts = [row["text"] for row in vault.chunks_for_workspace("general")]
            self.assertTrue(any("Beta" in text for text in texts))
            self.assertTrue(all("Alpha" not in text for text in texts))
            vault.lock()
        finally:
            tmp.cleanup()

    def test_chunker_version_bump_rebuilds_from_the_original(self) -> None:
        tmp, vault = _open()
        original = ingest_mod.CHUNKER_VERSION
        try:
            stored = vault.add_document("general", "note.txt", b"Policy reference code stays in the retention clause.\n")
            vault.process_available()
            self.assertEqual(vault.chunks_for_workspace("general")[0]["chunker_version"], original)
            ingest_mod.CHUNKER_VERSION = "text-v2"
            self.assertGreaterEqual(vault.reconcile_versions(), 1)
            self.assertEqual(vault.document_status(stored["id"])["status"], "stored")
            self.assertEqual(vault.chunks_for_workspace("general")[0]["chunker_version"], original)
            vault.process_available()
            rows = vault.chunks_for_workspace("general")
            self.assertTrue(rows)
            self.assertTrue(all(row["chunker_version"] == "text-v2" for row in rows))
            self.assertIn("retention", rows[0]["text"])
            vault.lock()
        finally:
            ingest_mod.CHUNKER_VERSION = original
            tmp.cleanup()

    def test_embedding_version_bump_rebuilds_from_the_original(self) -> None:
        tmp, vault = _open()
        original = embed_mod.EMBEDDING_VERSION
        import kb_vault.store as store_mod

        previous_enabled = store_mod.embeddings_enabled
        previous_available = store_mod.model_available
        previous_embed = store_mod.embed_passages
        store_mod.embeddings_enabled = lambda: True
        store_mod.model_available = lambda: True
        store_mod.embed_passages = lambda texts: [_axis(0) for _ in texts]
        try:
            stored = vault.add_document("general", "note.txt", b"Policy reference code stays in the retention clause.\n")
            vault.process_available()
            status = vault.document_status(stored["id"])
            self.assertEqual(status["status"], "embedded")
            self.assertEqual(status["embeddingVersion"], original)
            embed_mod.EMBEDDING_VERSION = "2"
            self.assertGreaterEqual(vault.reconcile_versions(), 1)
            self.assertEqual(vault.document_status(stored["id"])["status"], "stored")
            vault.process_available()
            status = vault.document_status(stored["id"])
            self.assertEqual(status["status"], "embedded")
            self.assertEqual(status["embeddingVersion"], "2")
            rows = vault.chunks_for_workspace("general")
            self.assertTrue(rows)
            self.assertTrue(all(row["embedding_version"] == "2" for row in rows))
            vault.lock()
        finally:
            embed_mod.EMBEDDING_VERSION = original
            store_mod.embeddings_enabled = previous_enabled
            store_mod.model_available = previous_available
            store_mod.embed_passages = previous_embed
            tmp.cleanup()

    def test_delete_removes_chunks_vectors_and_jobs(self) -> None:
        tmp, vault = _open()
        try:
            raw = b"Shared retention clause for both files.\n"
            first = vault.add_document("general", "a.txt", raw)
            second = vault.add_document("general", "b.txt", raw)
            vault.process_available()
            chunk_id = vault.chunks_for_workspace("general")[0]["chunk_id"]
            vault._conn.execute(
                "INSERT INTO vectors (chunk_id, embedding_model, embedding_version, embedding) VALUES (?, ?, ?, ?)",
                (chunk_id, "test-model", "9", b"0123"),
            )
            vault._conn.commit()
            vault.delete_document(first["id"])
            self.assertEqual(vault.blob_count(), 1)
            left = vault.chunks_for_workspace("general")
            self.assertTrue(left)
            self.assertTrue(all(row["document_id"] == second["id"] for row in left))
            self.assertEqual(
                vault._conn.execute("SELECT count(*) FROM vectors").fetchone()[0],
                0,
            )
            vault.delete_document(second["id"])
            self.assertEqual(vault.blob_count(), 0)
            self.assertEqual(vault.chunks_for_workspace("general"), [])
            self.assertEqual(vault._conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 0)
            self.assertEqual(vault._conn.execute("SELECT count(*) FROM ingest_jobs").fetchone()[0], 0)
            self.assertEqual(vault._conn.execute("SELECT count(*) FROM chunk_stage").fetchone()[0], 0)
            vault.lock()
        finally:
            tmp.cleanup()

    def test_failed_parse_can_be_retried_without_blocking_the_queue(self) -> None:
        tmp, vault = _open()
        real = ingest_mod.parse_upload
        calls = {"bad": 0}

        def flaky(filename: str, raw: bytes):
            if filename == "bad.txt":
                calls["bad"] += 1
                if calls["bad"] == 1:
                    raise ValueError("empty-text")
            return real(filename, raw)

        ingest_mod.parse_upload = flaky
        try:
            bad = vault.add_document("general", "bad.txt", b"this text is fine\n")
            good = vault.add_document("general", "good.txt", b"Policy reference code stays in the retention clause.\n")
            vault.process_available()
            bad_status = vault.document_status(bad["id"])
            good_status = vault.document_status(good["id"])
            self.assertEqual(bad_status["status"], "failed")
            self.assertEqual(bad_status["error"], "empty-text")
            self.assertEqual(bad_status["retryCount"], 1)
            self.assertIn(good_status["status"], {"indexed", "embedded"})
            self.assertTrue(vault.chunks_for_workspace("general"))
            vault.retry_document(bad["id"])
            self.assertEqual(vault.document_status(bad["id"])["status"], "stored")
            vault.process_available()
            self.assertIn(vault.document_status(bad["id"])["status"], {"indexed", "embedded"})
            self.assertIn(vault.document_status(good["id"])["status"], {"indexed", "embedded"})
            vault.lock()
        finally:
            ingest_mod.parse_upload = real
            tmp.cleanup()


class EmbeddingVersionTests(unittest.TestCase):
    def setUp(self) -> None:
        import kb_vault.retrieve as retrieve_mod

        self.retrieve = retrieve_mod
        self._enabled = retrieve_mod.embeddings_enabled
        self._available = retrieve_mod.model_available
        self._embed = retrieve_mod.embed_query
        retrieve_mod.embeddings_enabled = lambda: True
        retrieve_mod.model_available = lambda: True

        def embed_query(text: str) -> np.ndarray:
            row = np.zeros(384, dtype=np.float32)
            row[0] = 1.0
            return row

        retrieve_mod.embed_query = embed_query

    def tearDown(self) -> None:
        self.retrieve.embeddings_enabled = self._enabled
        self.retrieve.model_available = self._available
        self.retrieve.embed_query = self._embed

    def _chunk(self, chunk_id: str, text: str, embedding: bytes | None, version: str | None) -> dict:
        return {
            "chunk_id": chunk_id,
            "document_id": "doc",
            "filename": "note.txt",
            "location": "line 1",
            "chunk_sha256": chunk_id,
            "text": text,
            "embedding": embedding,
            "embedding_model": embed_mod.MODEL_NAME if version else None,
            "embedding_version": version,
        }

    def test_rank_ignores_vectors_from_another_version(self) -> None:
        current = self._chunk(
            "current",
            "Policy reference code stays in the retention clause.",
            _axis(0),
            embed_mod.EMBEDDING_VERSION,
        )
        other = self._chunk("other", "Wednesday the cafeteria serves stew.", _axis(0), "other-version")
        ranked, method = rank_chunks("retention clause", [current, other], 4, "general")
        self.assertEqual(method, "hybrid")
        self.assertEqual([item["chunk_id"] for item in ranked], ["current"])

    def test_unembedded_chunk_is_still_found_by_bm25(self) -> None:
        bare = self._chunk("bare", "Policy reference code stays in the retention clause.", None, None)
        embedded = self._chunk(
            "embedded",
            "Wednesday the cafeteria serves stew.",
            _axis(1),
            embed_mod.EMBEDDING_VERSION,
        )
        ranked, method = rank_chunks("retention clause", [bare, embedded], 4, "general")
        self.assertEqual(method, "hybrid")
        self.assertIn("bare", [item["chunk_id"] for item in ranked])
        self.assertNotIn("embedded", [item["chunk_id"] for item in ranked])
