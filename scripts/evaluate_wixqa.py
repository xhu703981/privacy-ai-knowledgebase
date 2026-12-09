#!/usr/bin/env python3
"""Evaluate retrieval performance on WixQA Q&A pairs.

Metrics:
- Recall@k: Whether any ground-truth article appears in top-k results
- MRR (Mean Reciprocal Rank): 1/rank of first ground-truth article
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple


def load_qa_pairs(qa_path: Path) -> List[dict]:
    """Load Q&A pairs from JSONL file."""
    pairs = []
    with open(qa_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                pairs.append(json.loads(line))
    return pairs


def article_id_from_chunk_id(chunk_id: str, id_to_article: Dict[str, str]) -> str:
    """Map chunk ID to article ID."""
    return id_to_article.get(chunk_id, "")


def build_chunk_to_article_map(documents_path: Path) -> Dict[str, str]:
    """Build mapping from chunk SHA to article ID."""
    with open(documents_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    chunk_to_article = {}
    for doc in data.get("documents", []):
        article_id = doc["id"]
        for chunk in doc["chunks"]:
            chunk_to_article[chunk["chunk_sha256"]] = article_id
    return chunk_to_article


def evaluate_retrieval(
    vault,
    workspace_id: str,
    qa_pairs: List[dict],
    chunk_to_article: Dict[str, str],
    top_k: int = 4,
) -> Dict[str, float]:
    """Evaluate retrieval performance on Q&A pairs.
    
    Returns:
        Dict with metrics: recall@k, mrr, num_evaluated
    """
    recalls = []
    reciprocal_ranks = []
    
    for i, qa in enumerate(qa_pairs, start=1):
        question = qa.get("question", "")
        ground_truth_ids = set(qa.get("article_ids", []))
        
        if not question or not ground_truth_ids:
            continue
        
        try:
            # Retrieve chunks
            chunks = vault.chunks_for_workspace(workspace_id)
            from kb_vault.retrieve import rank_chunks
            ranked, _ = rank_chunks(question, chunks, top_k, workspace_id)
            
            # Map retrieved chunks to article IDs
            retrieved_article_ids = []
            for chunk in ranked:
                chunk_sha = chunk.get("chunk_sha256", "")
                article_id = chunk_to_article.get(chunk_sha, "")
                if article_id and article_id not in retrieved_article_ids:
                    retrieved_article_ids.append(article_id)
            
            # Compute recall@k
            has_match = any(aid in ground_truth_ids for aid in retrieved_article_ids)
            recalls.append(1.0 if has_match else 0.0)
            
            # Compute reciprocal rank
            rr = 0.0
            for rank, article_id in enumerate(retrieved_article_ids, start=1):
                if article_id in ground_truth_ids:
                    rr = 1.0 / rank
                    break
            reciprocal_ranks.append(rr)
            
            if i % 20 == 0:
                print(f"  Evaluated {i}/{len(qa_pairs)} questions...")
        except Exception as e:
            print(f"Error evaluating question {i}: {e}")
            continue
    
    if not recalls:
        return {"recall@k": 0.0, "mrr": 0.0, "num_evaluated": 0}
    
    return {
        "recall@k": sum(recalls) / len(recalls),
        "mrr": sum(reciprocal_ranks) / len(reciprocal_ranks),
        "num_evaluated": len(recalls),
    }


def run_evaluation(
    vault,
    workspace_id: str,
    qa_path: Path,
    documents_path: Path,
    limit: int | None = None,
) -> Dict[str, float]:
    """Run full retrieval evaluation."""
    print(f"Loading Q&A pairs from {qa_path}...")
    qa_pairs = load_qa_pairs(qa_path)
    if limit is not None and limit > 0:
        qa_pairs = qa_pairs[:limit]
    print(f"Loaded {len(qa_pairs)} Q&A pairs")
    
    print("Building chunk-to-article mapping...")
    chunk_to_article = build_chunk_to_article_map(documents_path)
    print(f"Mapped {len(chunk_to_article)} chunks to articles")
    
    print("Evaluating retrieval...")
    metrics = evaluate_retrieval(vault, workspace_id, qa_pairs, chunk_to_article)
    
    return metrics


if __name__ == "__main__":
    # This script is meant to be used as a module
    # See tests/test_wixqa_integration.py for usage
    print("This script should be imported and used with a vault instance.")
    print("See tests/test_wixqa_integration.py for an example.")
