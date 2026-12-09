"""Integration test for WixQA dataset with retrieval evaluation.

This test requires the WixQA dataset to be downloaded first:
    python scripts/download_wixqa.py
    python scripts/ingest_wixqa.py
"""

import json
from pathlib import Path

import pytest

from kb_vault.store import Vault
from kb_vault.wixqa import ingest_wixqa_to_vault


@pytest.fixture
def repo_root():
    """Get repository root directory."""
    return Path(__file__).parent.parent.parent.parent


@pytest.fixture
def wixqa_data_dir(repo_root):
    """Get WixQA data directory."""
    return repo_root / "data" / "wixqa"


@pytest.fixture
def wixqa_documents_path(wixqa_data_dir):
    """Get path to processed WixQA documents."""
    return wixqa_data_dir / "kb_vault_documents.json"


@pytest.fixture
def wixqa_qa_path(wixqa_data_dir):
    """Get path to expertwritten Q&A pairs."""
    return wixqa_data_dir / "wixqa_expertwritten.jsonl"


def test_wixqa_data_exists(wixqa_documents_path, wixqa_qa_path):
    """Test that WixQA data has been downloaded."""
    if not wixqa_documents_path.exists():
        pytest.skip("WixQA data not downloaded. Run: python scripts/download_wixqa.py && python scripts/ingest_wixqa.py")
    if not wixqa_qa_path.exists():
        pytest.skip("WixQA Q&A data not downloaded. Run: python scripts/download_wixqa.py")


def test_full_wixqa_ingestion(tmp_path, wixqa_documents_path):
    """Test ingesting a subset of WixQA documents."""
    if not wixqa_documents_path.exists():
        pytest.skip("WixQA data not downloaded")
    
    # Create vault
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-wixqa-passphrase-12345678")
    vault.unlock("test-wixqa-passphrase-12345678")
    
    # Create workspace
    workspace = vault.create_workspace("Enterprise Help Center")
    workspace_id = workspace["id"]
    
    # Ingest first 100 documents for faster testing
    result = ingest_wixqa_to_vault(vault, workspace_id, wixqa_documents_path, limit=100)
    
    assert result["ingested"] > 0
    assert result["total_chunks"] > 0
    print(f"\nIngested {result['ingested']} documents with {result['total_chunks']} chunks")
    
    # Verify retrieval works
    from kb_vault.retrieve import rank_chunks
    chunks = vault.chunks_for_workspace(workspace_id)
    
    test_queries = [
        "How do I set up email forwarding?",
        "What is the refund policy?",
        "How to change domain settings?",
    ]
    
    for query in test_queries:
        ranked, method = rank_chunks(query, chunks, top_k=4, workspace_id=workspace_id)
        print(f"\nQuery: {query}")
        print(f"  Retrieved {len(ranked)} chunks using {method}")
        if ranked:
            print(f"  Top result: {ranked[0]['text'][:100]}...")
    
    vault.lock()


def test_wixqa_retrieval_evaluation(tmp_path, wixqa_documents_path, wixqa_qa_path):
    """Test retrieval evaluation on WixQA Q&A pairs."""
    if not wixqa_documents_path.exists() or not wixqa_qa_path.exists():
        pytest.skip("WixQA data not downloaded")
    
    # Create vault
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-eval-passphrase-12345678")
    vault.unlock("test-eval-passphrase-12345678")
    
    # Create workspace
    workspace = vault.create_workspace("Evaluation Workspace")
    workspace_id = workspace["id"]
    
    # Ingest documents (limit for faster testing)
    ingest_result = ingest_wixqa_to_vault(vault, workspace_id, wixqa_documents_path, limit=200)
    print(f"\nIngested {ingest_result['ingested']} documents")
    
    # Run evaluation on subset of Q&A pairs
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent.parent / "scripts"))
    from evaluate_wixqa import run_evaluation
    
    metrics = run_evaluation(vault, workspace_id, wixqa_qa_path, wixqa_documents_path, limit=50)
    
    print(f"\nRetrieval Evaluation Results (50 Q&A pairs):")
    print(f"  Recall@4: {metrics['recall@k']:.3f}")
    print(f"  MRR: {metrics['mrr']:.3f}")
    print(f"  Evaluated: {metrics['num_evaluated']} questions")
    
    # We expect some retrieval to work
    assert metrics["num_evaluated"] > 0
    assert metrics["recall@k"] > 0.0
    
    vault.lock()


def test_wixqa_workspace_isolation(tmp_path, wixqa_documents_path):
    """Test that documents are properly isolated by workspace."""
    if not wixqa_documents_path.exists():
        pytest.skip("WixQA data not downloaded")
    
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-isolation-passphrase-12345678")
    vault.unlock("test-isolation-passphrase-12345678")
    
    # Create two workspaces
    workspace1 = vault.create_workspace("HR Help Center")
    workspace2 = vault.create_workspace("IT Help Center")
    
    # Ingest different subsets to each
    result1 = ingest_wixqa_to_vault(vault, workspace1["id"], wixqa_documents_path, limit=10)
    result2 = ingest_wixqa_to_vault(vault, workspace2["id"], wixqa_documents_path, limit=15)
    
    # Verify isolation
    chunks1 = vault.chunks_for_workspace(workspace1["id"])
    chunks2 = vault.chunks_for_workspace(workspace2["id"])
    
    # Different number of chunks
    assert len(chunks1) != len(chunks2)
    print(f"\nWorkspace isolation verified:")
    print(f"  Workspace 1: {len(chunks1)} chunks")
    print(f"  Workspace 2: {len(chunks2)} chunks")
    
    # No chunk overlap
    chunk_ids1 = {chunk["chunk_id"] for chunk in chunks1}
    chunk_ids2 = {chunk["chunk_id"] for chunk in chunks2}
    assert len(chunk_ids1 & chunk_ids2) == 0
    
    vault.lock()
