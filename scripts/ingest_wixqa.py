#!/usr/bin/env python3
"""Ingest Wix/WixQA dataset into kb-vault format.

This script converts the WixQA knowledge base corpus into the format
expected by kb-vault (chunks with text, location, embeddings).
"""

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

# Target chunk size and overlap match kb-vault defaults
TARGET = 900
OVERLAP = 120


@dataclass
class WixArticle:
    """Parsed Wix help article."""
    id: str
    url: str
    contents: str
    article_type: str


@dataclass
class DocumentChunk:
    """Chunk compatible with kb-vault's ParsedChunk format."""
    chunk_index: int
    location: str
    text: str
    chunk_sha256: str


def doc_sha256(text: str) -> str:
    """Compute document SHA-256."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chunk_sha256(document_sha: str, location: str, chunk_index: int, text: str) -> str:
    """Compute chunk SHA-256 matching kb-vault format."""
    material = f"{document_sha}:{location}:{chunk_index}:{text}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def clean_html_text(html: str) -> str:
    """Remove HTML tags and clean up whitespace."""
    # Strip HTML tags
    text = re.sub(r'<[^>]+>', '', html)
    # Decode common HTML entities
    text = text.replace('&nbsp;', ' ')
    text = text.replace('&amp;', '&')
    text = text.replace('&lt;', '<')
    text = text.replace('&gt;', '>')
    text = text.replace('&quot;', '"')
    text = text.replace('&#39;', "'")
    # Clean up whitespace
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def split_into_chunks(text: str, article_id: str) -> List[DocumentChunk]:
    """Split article text into overlapping chunks."""
    text = text.strip()
    if len(text) <= TARGET:
        return [
            DocumentChunk(
                chunk_index=0,
                location=f"article {article_id}",
                text=text,
                chunk_sha256=chunk_sha256(doc_sha256(text), f"article {article_id}", 0, text),
            )
        ] if text else []
    
    chunks: List[DocumentChunk] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + TARGET)
        chunk_text = text[start:end].strip()
        if chunk_text:
            location = f"article {article_id}, part {len(chunks) + 1}"
            chunks.append(
                DocumentChunk(
                    chunk_index=len(chunks),
                    location=location,
                    text=chunk_text,
                    chunk_sha256=chunk_sha256(doc_sha256(text), location, len(chunks), chunk_text),
                )
            )
        if end == len(text):
            break
        start = max(0, end - OVERLAP)
    return chunks


def parse_wix_article(article_data: dict) -> Tuple[WixArticle, List[DocumentChunk]]:
    """Parse a Wix article and chunk it."""
    article = WixArticle(
        id=article_data["id"],
        url=article_data.get("url", ""),
        contents=clean_html_text(article_data.get("contents", "")),
        article_type=article_data.get("article_type", "article"),
    )
    
    if not article.contents:
        return article, []
    
    chunks = split_into_chunks(article.contents, article.id)
    return article, chunks


def load_wix_corpus(corpus_path: Path) -> List[dict]:
    """Load WixQA corpus from JSONL file."""
    articles = []
    with open(corpus_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                articles.append(json.loads(line))
    return articles


def ingest_to_kb_format(corpus_path: Path, output_path: Path) -> dict:
    """Convert WixQA corpus to kb-vault document format."""
    articles_data = load_wix_corpus(corpus_path)
    
    documents = []
    total_chunks = 0
    empty_articles = 0
    
    print(f"Processing {len(articles_data)} articles...")
    
    for i, article_data in enumerate(articles_data, start=1):
        article, chunks = parse_wix_article(article_data)
        
        if not chunks:
            empty_articles += 1
            continue
        
        doc = {
            "id": article.id,
            "url": article.url,
            "article_type": article.article_type,
            "original_length": len(article.contents),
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
        documents.append(doc)
        total_chunks += len(chunks)
        
        if i % 500 == 0:
            print(f"  Processed {i}/{len(articles_data)} articles...")
    
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "dataset": "Wix/WixQA",
                "license": "MIT",
                "source": "https://huggingface.co/datasets/Wix/WixQA",
                "document_count": len(documents),
                "total_chunks": total_chunks,
                "empty_articles": empty_articles,
                "documents": documents,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )
    
    print(f"\nIngestion complete!")
    print(f"  Documents: {len(documents)}")
    print(f"  Total chunks: {total_chunks}")
    print(f"  Empty articles skipped: {empty_articles}")
    print(f"  Output: {output_path}")
    
    return {
        "document_count": len(documents),
        "total_chunks": total_chunks,
        "empty_articles": empty_articles,
    }


if __name__ == "__main__":
    repo_root = Path(__file__).parent.parent
    corpus_path = repo_root / "data" / "wixqa" / "wix_kb_corpus.jsonl"
    output_path = repo_root / "data" / "wixqa" / "kb_vault_documents.json"
    
    if not corpus_path.exists():
        print(f"Error: Corpus not found at {corpus_path}")
        print("Run 'python scripts/download_wixqa.py' first.")
        sys.exit(1)
    
    ingest_to_kb_format(corpus_path, output_path)
