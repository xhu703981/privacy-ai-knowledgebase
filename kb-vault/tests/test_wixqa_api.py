"""The committed Wix sample is retrieved by the local vault."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"

from kb_vault.ingest import parse_upload  # noqa: E402
from kb_vault.retrieve import rank_chunks  # noqa: E402
from kb_vault.store import Vault  # noqa: E402

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "wixqa" / "sample_corpus.json"


class WixSampleRetrievalTests(unittest.TestCase):
    def test_sample_rsvp_article_is_retrieved_locally(self) -> None:
        records = json.loads(SAMPLE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            vault = Vault(Path(tmp))
            vault.init("sample-passphrase-12345678")
            vault.unlock("sample-passphrase-12345678")
            for record in records:
                raw = (record.get("contents") or "").encode("utf-8")
                filename = f"wix-{record['id']}.txt"
                document_sha, chunks = parse_upload(filename, raw)
                vault.add_document("general", filename, raw, chunks, document_sha)
            rows = vault.chunks_for_workspace("general")
            ranked, method = rank_chunks("How do guests RSVP for a Wix event that has no tickets?", rows, 4, "general")
            self.assertEqual(method, "bm25")
            self.assertTrue(ranked)
            self.assertIn("RSVP", ranked[0]["text"])
            vault.lock()


if __name__ == "__main__":
    unittest.main()
