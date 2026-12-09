"""WixQA dataset integration for kb-vault.

Provides functions to load and ingest the Wix/WixQA enterprise knowledge base
dataset into the vault's encrypted storage.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import List

from .ingest import ParsedChunk, doc_sha256


@dataclass
class WixDocument:
    """A document from the WixQA corpus."""
    id: str
    url: str
    article_type: str
    chunks: List[ParsedChunk]


def load_wixqa_documents(json_path: Path) -> List[WixDocument]:
    """Load pre-processed WixQA documents from JSON."""
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    documents: List[WixDocument] = []
    for doc_data in data.get("documents", []):
        chunks = [
            ParsedChunk(
                chunk_index=chunk["chunk_index"],
                location=chunk["location"],
                text=chunk["text"],
                chunk_sha256=chunk["chunk_sha256"],
            )
            for chunk in doc_data["chunks"]
        ]
        documents.append(
            WixDocument(
                id=doc_data["id"],
                url=doc_data.get("url", ""),
                article_type=doc_data.get("article_type", "article"),
                chunks=chunks,
            )
        )
    return documents


def ingest_wixqa_to_vault(vault, workspace_id: str, json_path: Path, limit: int | None = None) -> dict:
    """Ingest WixQA documents into a vault workspace.
    
    Args:
        vault: Unlocked Vault instance
        workspace_id: Target workspace ID
        json_path: Path to kb_vault_documents.json
        limit: Optional limit on number of documents to ingest
        
    Returns:
        Dict with ingestion statistics
    """
    documents = load_wixqa_documents(json_path)
    
    if limit is not None and limit > 0:
        documents = documents[:limit]
    
    ingested = 0
    total_chunks = 0
    errors = 0
    
    for doc in documents:
        if not doc.chunks:
            continue
        
        try:
            # Create a synthetic "file" for the article
            # WixQA articles are HTML/text, not actual files
            filename = f"wix-article-{doc.id[:8]}.txt"
            # Reconstruct full text
            full_text = "\n\n".join(chunk.text for chunk in doc.chunks)
            raw_bytes = full_text.encode("utf-8")
            document_sha = doc_sha256(raw_bytes)
            
            vault.add_document(workspace_id, filename, raw_bytes, doc.chunks, document_sha)
            ingested += 1
            total_chunks += len(doc.chunks)
        except Exception as e:
            errors += 1
            if errors <= 5:
                print(f"Error ingesting {doc.id}: {e}")
    
    return {
        "ingested": ingested,
        "total_chunks": total_chunks,
        "errors": errors,
        "total_documents": len(documents),
    }
