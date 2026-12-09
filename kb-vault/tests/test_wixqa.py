"""WixQA corpus loading uses the vault's own text parser and store."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"

from kb_vault.retrieve import rank_chunks  # noqa: E402
from kb_vault.store import Vault  # noqa: E402
from kb_vault.wixqa import (  # noqa: E402
    article_id_from_filename,
    chunks_from_records,
    ingest_corpus_file,
)

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "wixqa" / "sample_corpus.json"

ARTICLE = {
    "id": "article-email-forwarding",
    "url": "https://support.wix.com/en/article/email-forwarding",
    "article_type": "article",
    "title": "Email forwarding",
    "contents": (
        "How to set up email forwarding in Wix. First, go to your dashboard. "
        "Then click Email Settings and configure forwarding rules for the mailbox."
    ),
}


class WixqaIngestTests(unittest.TestCase):
    def test_sample_file_is_committed(self) -> None:
        self.assertTrue(SAMPLE.is_file(), "data/wixqa/sample_corpus.json should be in the repo")
        records = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(records), 2)
        self.assertIn("contents", records[0])
        self.assertIn("id", records[0])

    def test_ingest_and_retrieve_from_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "corpus.json"
            path.write_text(json.dumps([ARTICLE]), encoding="utf-8")
            vault = Vault(Path(tmp) / "vault")
            vault.init("test-passphrase-12345678")
            vault.unlock("test-passphrase-12345678")
            result = ingest_corpus_file(vault, "general", path)
            self.assertEqual(result["ingested"], 1)
            self.assertGreaterEqual(result["total_chunks"], 1)
            self.assertEqual(result["errors"], 0)
            stored = vault.chunks_for_workspace("general")
            self.assertGreaterEqual(len(stored), 1)
            self.assertEqual(article_id_from_filename(stored[0]["filename"]), ARTICLE["id"])
            ranked, method = rank_chunks("email forwarding dashboard", stored, 4, "general")
            self.assertEqual(method, "bm25")
            self.assertTrue(ranked)
            self.assertIn("email forwarding", ranked[0]["text"].lower())
            vault.lock()

    def test_empty_article_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "corpus.json"
            path.write_text(json.dumps([{"id": "empty", "contents": "   "}]), encoding="utf-8")
            vault = Vault(Path(tmp) / "vault")
            vault.init("test-passphrase-12345678")
            vault.unlock("test-passphrase-12345678")
            result = ingest_corpus_file(vault, "general", path)
            self.assertEqual(result["ingested"], 0)
            self.assertEqual(vault.list_documents("general"), [])
            vault.lock()

    def test_committed_sample_chunks(self) -> None:
        records = json.loads(SAMPLE.read_text(encoding="utf-8"))
        chunks = chunks_from_records(records, limit=3)
        self.assertGreaterEqual(len(chunks), 3)
        joined = " ".join(chunk["text"] for chunk in chunks)
        self.assertIn("Registration Form", joined)
