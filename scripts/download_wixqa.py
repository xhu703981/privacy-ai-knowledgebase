#!/usr/bin/env python3
"""Download and prepare the Wix/WixQA enterprise knowledge base dataset.

Dataset: Wix/WixQA
License: MIT
Source: https://huggingface.co/datasets/Wix/WixQA
Size: 6,221 help center articles + Q&A pairs for evaluation
"""

import json
import os
import sys
from pathlib import Path

try:
    from datasets import load_dataset
except ImportError:
    print("Installing datasets library...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "datasets"])
    from datasets import load_dataset


def download_wixqa(output_dir: Path) -> None:
    """Download WixQA dataset from HuggingFace and save locally."""
    output_dir.mkdir(parents=True, exist_ok=True)
    
    print("Downloading Wix/WixQA dataset from HuggingFace...")
    
    # Download the knowledge base corpus (6,221 articles)
    print("Loading wix_kb_corpus...")
    kb_corpus = load_dataset("Wix/WixQA", "wix_kb_corpus", split="train")
    
    # Download Q&A sets for evaluation
    print("Loading wixqa_expertwritten (200 Q&A pairs)...")
    expertwritten = load_dataset("Wix/WixQA", "wixqa_expertwritten", split="train")
    
    print("Loading wixqa_simulated (200 Q&A pairs)...")
    simulated = load_dataset("Wix/WixQA", "wixqa_simulated", split="train")
    
    print("Loading wixqa_synthetic (6,221 Q&A pairs)...")
    synthetic = load_dataset("Wix/WixQA", "wixqa_synthetic", split="train")
    
    # Save corpus
    corpus_path = output_dir / "wix_kb_corpus.jsonl"
    print(f"Saving corpus to {corpus_path}...")
    with open(corpus_path, "w", encoding="utf-8") as f:
        for article in kb_corpus:
            f.write(json.dumps(article, ensure_ascii=False) + "\n")
    
    # Save Q&A sets
    for name, dataset in [
        ("expertwritten", expertwritten),
        ("simulated", simulated),
        ("synthetic", synthetic),
    ]:
        qa_path = output_dir / f"wixqa_{name}.jsonl"
        print(f"Saving {name} Q&A to {qa_path}...")
        with open(qa_path, "w", encoding="utf-8") as f:
            for qa in dataset:
                f.write(json.dumps(qa, ensure_ascii=False) + "\n")
    
    # Save a small sample for testing (first 10 articles)
    sample_path = output_dir / "sample_corpus.json"
    print(f"Saving sample to {sample_path}...")
    sample = [dict(article) for article in kb_corpus.select(range(min(10, len(kb_corpus))))]
    with open(sample_path, "w", encoding="utf-8") as f:
        json.dump(sample, f, indent=2, ensure_ascii=False)
    
    # Create metadata
    metadata = {
        "dataset": "Wix/WixQA",
        "license": "MIT",
        "source": "https://huggingface.co/datasets/Wix/WixQA",
        "paper": "https://arxiv.org/abs/2505.08643",
        "description": "Enterprise RAG Question-Answering Benchmark with Wix Help Center corpus",
        "corpus_size": len(kb_corpus),
        "qa_expertwritten": len(expertwritten),
        "qa_simulated": len(simulated),
        "qa_synthetic": len(synthetic),
        "downloaded": True,
    }
    metadata_path = output_dir / "metadata.json"
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)
    
    print(f"\nDownload complete!")
    print(f"  Corpus: {len(kb_corpus)} articles")
    print(f"  Expert Q&A: {len(expertwritten)} pairs")
    print(f"  Simulated Q&A: {len(simulated)} pairs")
    print(f"  Synthetic Q&A: {len(synthetic)} pairs")
    print(f"  Output: {output_dir}")


if __name__ == "__main__":
    repo_root = Path(__file__).parent.parent
    data_dir = repo_root / "data" / "wixqa"
    
    download_wixqa(data_dir)
    
    print("\nTo use this dataset with kb-vault:")
    print(f"  python scripts/ingest_wixqa.py")
