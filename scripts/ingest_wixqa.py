#!/usr/bin/env python3
"""Chunk the downloaded Wix/WixQA corpus with the kb-vault text parser.

Writes a JSON summary of document and chunk counts. The full chunk file is
large and is gitignored. Retrieval uses the same parser at load time.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "kb-vault" / "src"))

from kb_vault.wixqa import article_bytes, article_filename, iter_corpus  # noqa: E402
from kb_vault.ingest import parse_upload  # noqa: E402


def main() -> None:
    corpus_path = REPO / "data" / "wixqa" / "wix_kb_corpus.jsonl"
    output_path = REPO / "data" / "wixqa" / "kb_vault_documents.json"
    if not corpus_path.is_file():
        print(f"Corpus not found at {corpus_path}")
        print("Run: python scripts/download_wixqa.py")
        sys.exit(1)

    documents = []
    total_chunks = 0
    empty = 0
    for index, record in enumerate(iter_corpus(corpus_path), start=1):
        article_id = str(record.get("id") or "")
        raw = article_bytes(record)
        if not article_id or not raw.strip():
            empty += 1
            continue
        filename = article_filename(article_id)
        document_sha, chunks = parse_upload(filename, raw)
        documents.append(
            {
                "id": article_id,
                "url": record.get("url") or "",
                "article_type": record.get("article_type") or "article",
                "filename": filename,
                "doc_sha256": document_sha,
                "chunk_count": len(chunks),
                "chunks": [
                    {
                        "chunk_index": chunk.chunk_index,
                        "location": chunk.location,
                        "text": chunk.text,
                        "chunk_sha256": chunk.chunk_sha256,
                    }
                    for chunk in chunks
                ],
            }
        )
        total_chunks += len(chunks)
        if index % 1000 == 0:
            print(f"  Processed {index} articles...")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "dataset": "Wix/WixQA",
        "license": "MIT",
        "source": "https://huggingface.co/datasets/Wix/WixQA",
        "document_count": len(documents),
        "total_chunks": total_chunks,
        "empty_articles": empty,
        "documents": documents,
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Documents: {len(documents)}")
    print(f"Chunks: {total_chunks}")
    print(f"Empty skipped: {empty}")
    print(f"Wrote {output_path}")


if __name__ == "__main__":
    main()
