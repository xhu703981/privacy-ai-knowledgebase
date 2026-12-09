#!/usr/bin/env python3
"""Measure article Recall@k and MRR for WixQA questions.

Uses kb_vault.retrieve.rank_chunks, the same ranker POST /retrieve calls.
Local embeddings stay off so the number matches a vault without the ONNX model.
The 1600-character prompt budget is lifted only inside this process so Recall@k
counts ranked articles rather than how many passages fit in one sealed request.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "kb-vault" / "src"))

import kb_vault.retrieve as retrieve  # noqa: E402
from kb_vault.retrieve import rank_chunks  # noqa: E402
from kb_vault.wixqa import article_id_from_filename, chunks_from_records, iter_corpus  # noqa: E402


def load_questions(path: Path, limit: int | None) -> list[dict]:
    questions = []
    for record in iter_corpus(path):
        if record.get("question") and record.get("article_ids"):
            questions.append(record)
        if limit is not None and len(questions) >= limit:
            break
    return questions


def unique_articles(ranked: list[dict]) -> list[str]:
    found: list[str] = []
    for chunk in ranked:
        article_id = chunk.get("document_id") or article_id_from_filename(chunk.get("filename") or "")
        if article_id and article_id not in found:
            found.append(article_id)
    return found


def evaluate(chunks: list[dict], questions: list[dict], cutoff: int) -> dict:
    retrieve.CONTEXT_CHAR_BUDGET = 10**9
    recalls = []
    reciprocal = []
    for index, item in enumerate(questions, start=1):
        gold = set(item["article_ids"])
        ranked, method = rank_chunks(item["question"], chunks, cutoff, "wixqa-eval")
        articles = unique_articles(ranked)
        hit_rank = 0
        for rank, article_id in enumerate(articles, start=1):
            if article_id in gold:
                hit_rank = rank
                break
        recalls.append(1.0 if hit_rank and hit_rank <= cutoff else 0.0)
        reciprocal.append(1.0 / hit_rank if hit_rank else 0.0)
        if index % 40 == 0:
            print(f"  {index}/{len(questions)}", flush=True)
    count = len(questions)
    return {
        "method": method if questions else "bm25",
        "questions": count,
        "cutoff": cutoff,
        "recall_at_k": (sum(recalls) / count) if count else 0.0,
        "mrr": (sum(reciprocal) / count) if count else 0.0,
        "hits": int(sum(recalls)),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--questions", type=int, default=200, help="How many expert Q&A pairs to score")
    parser.add_argument("--k", type=int, default=4)
    parser.add_argument("--corpus-limit", type=int, default=None, help="Index only the first N articles")
    args = parser.parse_args()

    data = REPO / "data" / "wixqa"
    corpus_path = data / "wix_kb_corpus.jsonl"
    questions_path = data / "wixqa_expertwritten.jsonl"
    if not corpus_path.is_file() or not questions_path.is_file():
        print("Missing WixQA files. Run: python scripts/download_wixqa.py")
        sys.exit(1)

    print("Chunking corpus with the vault text parser...", flush=True)
    chunks = chunks_from_records(iter_corpus(corpus_path), limit=args.corpus_limit)
    print(f"Indexed chunks: {len(chunks)}", flush=True)
    questions = load_questions(questions_path, args.questions)
    print(f"Scoring {len(questions)} expert questions at k={args.k}", flush=True)
    metrics = evaluate(chunks, questions, args.k)
    metrics.update(
        {
            "dataset": "Wix/WixQA",
            "license": "MIT",
            "source": "https://huggingface.co/datasets/Wix/WixQA",
            "split": "wixqa_expertwritten",
            "embeddings": False,
            "ranker": "kb_vault.retrieve.rank_chunks",
            "indexed_chunks": len(chunks),
        }
    )
    out = data / "eval_results.json"
    out.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
