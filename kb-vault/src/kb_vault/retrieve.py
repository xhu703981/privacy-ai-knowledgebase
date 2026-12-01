"""Deterministic English retrieval. Embeddings stay local and off by default."""

from __future__ import annotations

import os
import re

from rank_bm25 import BM25Okapi

TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")


def embeddings_enabled() -> bool:
    return os.environ.get("ENABLE_LOCAL_EMBEDDINGS", "").strip().lower() in {"1", "true", "yes", "on"}


def retrieval_method() -> str:
    """BM25 is the live ranker. A local ONNX model can later join by RRF.

    This build never calls an external embedding API. If the flag is on and no
    local model file is configured, the method name says so and BM25 still runs.
    """
    if not embeddings_enabled():
        return "bm25"
    model = os.environ.get("LOCAL_EMBEDDING_MODEL", "").strip()
    if not model or not os.path.isfile(model):
        return "bm25-embeddings-unavailable"
    return "bm25-local-onnx-pending"


def tokenize(text: str) -> list[str]:
    return [match.group(0).lower() for match in TOKEN.finditer(text or "")]


def rrf_fuse(left: list[str], right: list[str], k: int = 60) -> list[str]:
    """Reserved for a future local vector list. Not used while embeddings are off."""
    scores: dict[str, float] = {}
    for rank, item in enumerate(left):
        scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    for rank, item in enumerate(right):
        scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores, key=lambda item: scores[item], reverse=True)


def rank_chunks(query: str, chunks: list[dict], top_k: int) -> list[dict]:
    if not chunks or top_k <= 0:
        return []
    corpus = [tokenize(chunk["text"]) for chunk in chunks]
    if all(len(tokens) == 0 for tokens in corpus):
        return []
    # BM25Okapi rejects an empty document list entry; keep a placeholder token.
    safe = [tokens or ["__empty__"] for tokens in corpus]
    model = BM25Okapi(safe)
    query_tokens = tokenize(query)
    query_set = set(query_tokens)
    scores = model.get_scores(query_tokens)
    # BM25 IDF goes negative when a term is in every chunk (including a one-chunk vault).
    # An exact identifier overlap keeps CANARY-8841-style tokens ranked anyway.
    ranked_index = []
    for index, tokens in enumerate(safe):
        overlap = len(query_set.intersection(tokens))
        bm25 = float(scores[index])
        if overlap <= 0 and bm25 <= 0:
            continue
        ranked_index.append((overlap, bm25, index))
    ranked_index.sort(reverse=True)
    ranked = []
    for overlap, bm25, index in ranked_index:
        item = dict(chunks[index])
        item["score"] = round(bm25 if bm25 > 0 else float(overlap), 6)
        ranked.append(item)
        if len(ranked) >= top_k:
            break
    return ranked
