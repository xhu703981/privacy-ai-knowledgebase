"""BM25 cache and cosine threshold. The cache stays in memory and is not written to disk."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"

from kb_vault.ingest import ParsedChunk  # noqa: E402
from kb_vault.retrieve import (  # noqa: E402
    cached_workspaces,
    drop_bm25_cache,
    last_retrieval_filter,
    rank_chunks,
    reset_retrieval_counters,
    retrieval_counters,
)
from kb_vault.store import Vault  # noqa: E402


def _chunk(chunk_id: str, text: str, embedding: bytes | None = None) -> dict:
    return {
        "chunk_id": chunk_id,
        "document_id": "doc",
        "filename": "note.txt",
        "location": "line 1",
        "chunk_sha256": chunk_id,
        "text": text,
        "embedding": embedding,
    }


def _axis(index: int) -> bytes:
    row = np.zeros(384, dtype=np.float32)
    row[index] = 1.0
    return row.tobytes()


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
        drop_bm25_cache()
        reset_retrieval_counters()
        self.chunks = [
            _chunk("a", "Policy reference code stays in the retention clause."),
            _chunk("b", "Wednesday the cafeteria serves stew."),
        ]

    def test_second_query_hits_the_cache(self) -> None:
        rank_chunks("retention clause", self.chunks, 4, "general")
        rank_chunks("retention clause", self.chunks, 4, "general")
        counts = retrieval_counters()
        self.assertEqual(counts["misses"], 1)
        self.assertEqual(counts["hits"], 1)
        self.assertEqual(cached_workspaces(), {"general"})

    def test_add_and_delete_drop_that_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Vault(Path(tmp))
            vault.init("vault-demo-passphrase")
            vault.unlock("vault-demo-passphrase")
            first = ParsedChunk(0, "line 1", "Policy reference code stays in the retention clause.", "aa")
            vault.add_document("general", "one.txt", b"one", [first], "doc-1")
            rows = vault.chunks_for_workspace("general")
            rank_chunks("retention clause", rows, 4, "general")
            self.assertIn("general", cached_workspaces())
            second = ParsedChunk(0, "line 1", "A second retention clause was added later.", "bb")
            vault.add_document("general", "two.txt", b"two", [second], "doc-2")
            self.assertNotIn("general", cached_workspaces())
            rows = vault.chunks_for_workspace("general")
            rank_chunks("retention clause", rows, 4, "general")
            self.assertIn("general", cached_workspaces())
            document_id = vault.list_documents("general")[0]["id"]
            vault.delete_document(document_id)
            self.assertNotIn("general", cached_workspaces())
            names = {path.name for path in Path(tmp).rglob("*") if path.is_file()}
            self.assertTrue(names)
            self.assertFalse(any(name.endswith(".bm25") or name == "bm25-cache.json" for name in names))

    def test_reindex_and_lock_drop_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Vault(Path(tmp))
            vault.init("vault-demo-passphrase")
            vault.unlock("vault-demo-passphrase")
            chunk = ParsedChunk(0, "line 1", "Policy reference code stays in the retention clause.", "aa")
            vault.add_document("general", "one.txt", b"one", [chunk], "doc-1")
            rows = vault.chunks_for_workspace("general")
            rank_chunks("retention clause", rows, 4, "general")
            self.assertIn("general", cached_workspaces())

            import kb_vault.store as store_module

            store_module.embeddings_enabled = lambda: True
            store_module.model_available = lambda: True
            store_module.embed_passages = lambda texts: [_axis(0) for _ in texts]
            try:
                vault._reindex_embeddings()
            finally:
                store_module.embeddings_enabled = __import__(
                    "kb_vault.embed", fromlist=["embeddings_enabled"]
                ).embeddings_enabled
                store_module.model_available = __import__(
                    "kb_vault.embed", fromlist=["model_available"]
                ).model_available
                store_module.embed_passages = __import__(
                    "kb_vault.embed", fromlist=["embed_passages"]
                ).embed_passages
            self.assertNotIn("general", cached_workspaces())
            rank_chunks("retention clause", rows, 4, "general")
            self.assertIn("general", cached_workspaces())
            vault.lock()
            self.assertEqual(cached_workspaces(), set())


class CosineTests(unittest.TestCase):
    def setUp(self) -> None:
        drop_bm25_cache()
        reset_retrieval_counters()
        os.environ["RETRIEVAL_MIN_COSINE"] = "0.50"
        import kb_vault.retrieve as retrieve_module

        self.retrieve = retrieve_module
        self._enabled = retrieve_module.embeddings_enabled
        self._available = retrieve_module.model_available
        self._embed = retrieve_module.embed_query
        retrieve_module.embeddings_enabled = lambda: True
        retrieve_module.model_available = lambda: True

        def embed_query(text: str) -> np.ndarray:
            row = np.zeros(384, dtype=np.float32)
            if "orthogonal" in text:
                row[2] = 1.0
            elif "payout" in text:
                row[0] = 1.0
            else:
                row[1] = 1.0
            return row

        retrieve_module.embed_query = embed_query
        self.chunks = [
            _chunk("finance", "The indemnification ceiling is stated in Clause 9.2.", _axis(0)),
            _chunk("kitchen", "Wednesday the cafeteria serves stew.", _axis(1)),
        ]

    def tearDown(self) -> None:
        self.retrieve.embeddings_enabled = self._enabled
        self.retrieve.model_available = self._available
        self.retrieve.embed_query = self._embed
        os.environ.pop("RETRIEVAL_MIN_COSINE", None)

    def test_unrelated_query_returns_no_chunks(self) -> None:
        ranked, method = rank_chunks("indemnification orthogonal", self.chunks, 4, "legal")
        self.assertEqual(method, "hybrid")
        self.assertEqual(ranked, [])
        report = last_retrieval_filter()
        self.assertEqual(report["min_cosine"], 0.50)
        self.assertGreaterEqual(report["filtered_chunks"], 1)

    def test_related_query_returns_its_chunk(self) -> None:
        ranked, method = rank_chunks("maximum payout", self.chunks, 4, "legal")
        self.assertEqual(method, "hybrid")
        self.assertEqual([item["chunk_id"] for item in ranked], ["finance"])
        self.assertGreaterEqual(last_retrieval_filter()["filtered_chunks"], 1)


class RealModelTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(__file__).resolve().parents[2]
        os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "true"
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["FASTEMBED_CACHE_PATH"] = str(root / "kb-vault" / "models")
        os.environ.pop("RETRIEVAL_MIN_COSINE", None)
        drop_bm25_cache()
        from kb_vault.embed import embed_passages, model_available

        if not model_available():
            self.skipTest("local embedding model is not on disk")
        texts = [
            "The vendor's indemnification ceiling for direct damages is capped at $250,000 per incident (Clause 9.2).",
            "Wednesday the cafeteria serves stew. The shipping dock opens at 06:00 and closes at 18:00.",
        ]
        blobs = embed_passages(texts)
        self.chunks = [
            _chunk("clause", texts[0], blobs[0]),
            _chunk("kitchen", texts[1], blobs[1]),
        ]

    def test_default_threshold_keeps_a_related_chunk_and_drops_an_unrelated_query(self) -> None:
        unrelated, method = rank_chunks("quantum chromodynamics lattice spacing", self.chunks, 4, "measured")
        self.assertEqual(method, "hybrid")
        self.assertEqual(unrelated, [])
        self.assertEqual(last_retrieval_filter()["min_cosine"], 0.50)
        self.assertGreaterEqual(last_retrieval_filter()["filtered_chunks"], 1)
        related, _method = rank_chunks("What is our maximum financial payout exposure?", self.chunks, 4, "measured")
        self.assertTrue(any("Clause 9.2" in item["text"] for item in related))


if __name__ == "__main__":
    unittest.main()
