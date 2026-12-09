"""Tests for WixQA dataset integration."""

import json
import tempfile
from pathlib import Path

import pytest

from kb_vault.ingest import ParsedChunk, doc_sha256
from kb_vault.store import Vault
from kb_vault.wixqa import load_wixqa_documents, ingest_wixqa_to_vault


@pytest.fixture
def sample_wixqa_data():
    """Create sample WixQA data for testing."""
    return {
        "dataset": "Wix/WixQA",
        "license": "MIT",
        "document_count": 2,
        "total_chunks": 3,
        "documents": [
            {
                "id": "article123",
                "url": "https://support.wix.com/article/test-123",
                "article_type": "article",
                "original_length": 500,
                "chunk_count": 2,
                "chunks": [
                    {
                        "chunk_index": 0,
                        "location": "article article123, part 1",
                        "text": "How to set up email forwarding in Wix. First, go to your dashboard.",
                        "chunk_sha256": "abc123def456",
                    },
                    {
                        "chunk_index": 1,
                        "location": "article article123, part 2",
                        "text": "Then click on Email Settings and configure forwarding rules.",
                        "chunk_sha256": "def456ghi789",
                    },
                ],
            },
            {
                "id": "article456",
                "url": "https://support.wix.com/article/test-456",
                "article_type": "feature_request",
                "original_length": 300,
                "chunk_count": 1,
                "chunks": [
                    {
                        "chunk_index": 0,
                        "location": "article article456",
                        "text": "Payment processing setup guide for Wix Payments.",
                        "chunk_sha256": "ghi789jkl012",
                    },
                ],
            },
        ],
    }


def test_load_wixqa_documents(tmp_path, sample_wixqa_data):
    """Test loading WixQA documents from JSON."""
    json_path = tmp_path / "test_docs.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(sample_wixqa_data, f)
    
    documents = load_wixqa_documents(json_path)
    
    assert len(documents) == 2
    assert documents[0].id == "article123"
    assert documents[0].article_type == "article"
    assert len(documents[0].chunks) == 2
    assert documents[0].chunks[0].text.startswith("How to set up email")
    
    assert documents[1].id == "article456"
    assert documents[1].article_type == "feature_request"
    assert len(documents[1].chunks) == 1


def test_ingest_wixqa_to_vault(tmp_path, sample_wixqa_data):
    """Test ingesting WixQA documents into vault."""
    # Create sample data file
    json_path = tmp_path / "test_docs.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(sample_wixqa_data, f)
    
    # Create and initialize vault
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-passphrase-12345678")
    vault.unlock("test-passphrase-12345678")
    
    # Create workspace
    workspace = vault.create_workspace("WixQA Test")
    workspace_id = workspace["id"]
    
    # Ingest documents
    result = ingest_wixqa_to_vault(vault, workspace_id, json_path)
    
    assert result["ingested"] == 2
    assert result["total_chunks"] == 3
    assert result["errors"] == 0
    
    # Verify documents are in vault
    documents = vault.list_documents(workspace_id)
    assert len(documents) == 2
    
    # Verify chunks are retrievable
    chunks = vault.chunks_for_workspace(workspace_id)
    assert len(chunks) == 3
    
    # Verify retrieval works
    from kb_vault.retrieve import rank_chunks
    query = "email forwarding setup"
    ranked, method = rank_chunks(query, chunks, top_k=2, workspace_id=workspace_id)
    assert len(ranked) > 0
    assert any("email" in chunk["text"].lower() for chunk in ranked)
    
    vault.lock()


def test_ingest_wixqa_with_limit(tmp_path, sample_wixqa_data):
    """Test ingesting with document limit."""
    json_path = tmp_path / "test_docs.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(sample_wixqa_data, f)
    
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-passphrase-12345678")
    vault.unlock("test-passphrase-12345678")
    
    workspace = vault.create_workspace("WixQA Limited")
    workspace_id = workspace["id"]
    
    # Ingest only 1 document
    result = ingest_wixqa_to_vault(vault, workspace_id, json_path, limit=1)
    
    assert result["ingested"] == 1
    assert result["total_chunks"] == 2
    
    documents = vault.list_documents(workspace_id)
    assert len(documents) == 1
    
    vault.lock()


def test_empty_wixqa_document(tmp_path):
    """Test handling of documents with no chunks."""
    data = {
        "dataset": "Wix/WixQA",
        "document_count": 1,
        "documents": [
            {
                "id": "empty-article",
                "url": "",
                "article_type": "article",
                "chunk_count": 0,
                "chunks": [],
            }
        ],
    }
    
    json_path = tmp_path / "empty_docs.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir)
    vault.init("test-passphrase-12345678")
    vault.unlock("test-passphrase-12345678")
    
    workspace = vault.create_workspace("Empty Test")
    workspace_id = workspace["id"]
    
    result = ingest_wixqa_to_vault(vault, workspace_id, json_path)
    
    # Empty documents should be skipped
    assert result["ingested"] == 0
    assert result["total_chunks"] == 0
    
    vault.lock()
