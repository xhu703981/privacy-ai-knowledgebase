#!/usr/bin/env python3
"""Validate that WixQA dataset was downloaded and processed correctly."""

import json
import sys
from pathlib import Path


def validate_download(data_dir: Path) -> bool:
    """Validate downloaded WixQA files."""
    print("=" * 70)
    print("Validating WixQA Dataset Download")
    print("=" * 70)
    
    # Check metadata
    metadata_path = data_dir / "metadata.json"
    if not metadata_path.exists():
        print("❌ metadata.json not found")
        return False
    
    with open(metadata_path, "r") as f:
        metadata = json.load(f)
    
    print(f"\n✓ Dataset: {metadata['dataset']}")
    print(f"✓ License: {metadata['license']}")
    print(f"✓ Corpus size: {metadata['corpus_size']} articles")
    print(f"✓ Expert Q&A: {metadata['qa_expertwritten']} pairs")
    print(f"✓ Simulated Q&A: {metadata['qa_simulated']} pairs")
    print(f"✓ Synthetic Q&A: {metadata['qa_synthetic']} pairs")
    
    # Check corpus file
    corpus_path = data_dir / "wix_kb_corpus.jsonl"
    if not corpus_path.exists():
        print("\n❌ wix_kb_corpus.jsonl not found")
        return False
    
    # Count lines
    with open(corpus_path, "r") as f:
        corpus_lines = sum(1 for _ in f)
    print(f"\n✓ Corpus file: {corpus_lines} articles")
    
    # Check Q&A files
    for name in ["expertwritten", "simulated", "synthetic"]:
        qa_path = data_dir / f"wixqa_{name}.jsonl"
        if not qa_path.exists():
            print(f"❌ wixqa_{name}.jsonl not found")
            return False
        with open(qa_path, "r") as f:
            qa_lines = sum(1 for _ in f)
        print(f"✓ Q&A file ({name}): {qa_lines} pairs")
    
    # Check processed documents
    doc_path = data_dir / "kb_vault_documents.json"
    if not doc_path.exists():
        print("\n❌ kb_vault_documents.json not found")
        print("   Run: python scripts/ingest_wixqa.py")
        return False
    
    with open(doc_path, "r") as f:
        doc_data = json.load(f)
    
    print(f"\n✓ Processed documents: {doc_data['document_count']}")
    print(f"✓ Total chunks: {doc_data['total_chunks']}")
    print(f"✓ Empty articles skipped: {doc_data.get('empty_articles', 0)}")
    
    # Validate structure of a few documents
    if doc_data['documents']:
        sample_doc = doc_data['documents'][0]
        required_fields = ['id', 'url', 'article_type', 'chunks']
        missing = [f for f in required_fields if f not in sample_doc]
        if missing:
            print(f"\n❌ Sample document missing fields: {missing}")
            return False
        
        if sample_doc['chunks']:
            sample_chunk = sample_doc['chunks'][0]
            required_chunk_fields = ['chunk_index', 'location', 'text', 'chunk_sha256']
            missing_chunk = [f for f in required_chunk_fields if f not in sample_chunk]
            if missing_chunk:
                print(f"❌ Sample chunk missing fields: {missing_chunk}")
                return False
            
            print(f"\n✓ Document structure valid")
            print(f"  Sample article ID: {sample_doc['id'][:50]}")
            print(f"  Sample chunk location: {sample_chunk['location']}")
            print(f"  Sample text preview: {sample_chunk['text'][:100]}...")
    
    # Check sample corpus
    sample_path = data_dir / "sample_corpus.json"
    if sample_path.exists():
        with open(sample_path, "r") as f:
            sample = json.load(f)
        print(f"\n✓ Sample corpus: {len(sample)} articles")
    
    print("\n" + "=" * 70)
    print("✓ VALIDATION PASSED")
    print("=" * 70)
    print("\nDataset is ready for use with kb-vault.")
    print("To load into vault:")
    print("  1. Start services: ./start.sh --detach")
    print("  2. Use workbench UI or vault API to ingest")
    return True


if __name__ == "__main__":
    repo_root = Path(__file__).parent.parent
    data_dir = repo_root / "data" / "wixqa"
    
    if not data_dir.exists():
        print("❌ Data directory not found:", data_dir)
        print("\nRun: python scripts/download_wixqa.py")
        sys.exit(1)
    
    success = validate_download(data_dir)
    sys.exit(0 if success else 1)
