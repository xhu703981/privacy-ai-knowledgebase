#!/usr/bin/env python3
"""Run full retrieval evaluation on WixQA dataset.

This script:
1. Creates a temporary vault
2. Ingests the full WixQA corpus (or a specified limit)
3. Evaluates retrieval on expert-written Q&A pairs
4. Reports metrics: Recall@k and MRR
"""

import argparse
import sys
import tempfile
from pathlib import Path

# Add kb-vault to path
repo_root = Path(__file__).parent.parent
sys.path.insert(0, str(repo_root / "kb-vault" / "src"))

from kb_vault.store import Vault
from kb_vault.wixqa import ingest_wixqa_to_vault
from evaluate_wixqa import run_evaluation


def main():
    parser = argparse.ArgumentParser(description="Evaluate retrieval on WixQA dataset")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of documents to ingest (default: all)",
    )
    parser.add_argument(
        "--qa-limit",
        type=int,
        default=None,
        help="Limit number of Q&A pairs to evaluate (default: all 200)",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=4,
        help="Number of chunks to retrieve (default: 4)",
    )
    args = parser.parse_args()
    
    # Check data exists
    data_dir = repo_root / "data" / "wixqa"
    documents_path = data_dir / "kb_vault_documents.json"
    qa_path = data_dir / "wixqa_expertwritten.jsonl"
    
    if not documents_path.exists():
        print("Error: WixQA documents not found.")
        print("Run: python scripts/download_wixqa.py && python scripts/ingest_wixqa.py")
        sys.exit(1)
    
    if not qa_path.exists():
        print("Error: WixQA Q&A data not found.")
        print("Run: python scripts/download_wixqa.py")
        sys.exit(1)
    
    print("=" * 70)
    print("WixQA Retrieval Evaluation")
    print("=" * 70)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        vault_dir = Path(tmpdir) / "vault"
        
        # Create and initialize vault
        print("\nInitializing vault...")
        vault = Vault(vault_dir)
        vault.init("evaluation-passphrase-12345678")
        vault.unlock("evaluation-passphrase-12345678")
        
        # Create workspace
        workspace = vault.create_workspace("WixQA Evaluation")
        workspace_id = workspace["id"]
        
        # Ingest documents
        print(f"\nIngesting WixQA documents{f' (limit={args.limit})' if args.limit else ''}...")
        ingest_result = ingest_wixqa_to_vault(vault, workspace_id, documents_path, limit=args.limit)
        
        print(f"  Documents ingested: {ingest_result['ingested']}")
        print(f"  Total chunks: {ingest_result['total_chunks']}")
        if ingest_result['errors'] > 0:
            print(f"  Errors: {ingest_result['errors']}")
        
        # Run evaluation
        print(f"\nEvaluating retrieval on Q&A pairs{f' (limit={args.qa_limit})' if args.qa_limit else ''}...")
        metrics = run_evaluation(vault, workspace_id, qa_path, documents_path, limit=args.qa_limit)
        
        print("\n" + "=" * 70)
        print("RESULTS")
        print("=" * 70)
        print(f"Dataset: Wix/WixQA (MIT License)")
        print(f"Documents ingested: {ingest_result['ingested']}")
        print(f"Total chunks: {ingest_result['total_chunks']}")
        print(f"Questions evaluated: {metrics['num_evaluated']}")
        print(f"Top-k: {args.top_k}")
        print()
        print(f"Recall@{args.top_k}: {metrics['recall@k']:.3f}")
        print(f"MRR: {metrics['mrr']:.3f}")
        print("=" * 70)
        
        vault.lock()


if __name__ == "__main__":
    main()
