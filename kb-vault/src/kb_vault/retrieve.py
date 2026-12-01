"""Workspace retrieval. BM25 stays exact for identifiers. Local ONNX cosine joins by RRF when enabled."""

from __future__ import annotations

import re

import numpy as np
from rank_bm25 import BM25Okapi

from .embed import embed_query, embeddings_enabled, model_available, vector_from_blob

TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
# A total passage budget keeps the sealed /e2e/invoke blob near the size that already succeeded.
CONTEXT_CHAR_BUDGET = 1600
RRF_K = 60
STOPWORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "was",
    "were",
    "be",
    "to",
    "of",
    "and",
    "or",
    "for",
    "in",
    "on",
    "at",
    "by",
    "with",
    "from",
    "our",
    "your",
    "what",
    "which",
    "who",
    "how",
    "when",
    "where",
    "why",
    "this",
    "that",
    "it",
    "its",
    "as",
    "per",
    "not",
}


def retrieval_method() -> str:
    if embeddings_enabled() and model_available():
        return "hybrid"
    return "bm25"


def tokenize(text: str) -> list[str]:
    return [match.group(0).lower() for match in TOKEN.finditer(text or "")]


def rrf_fuse(left: list[str], right: list[str], k: int = RRF_K) -> list[str]:
    """Fuse two ranked id lists. Rank is 1-based: 1 / (k + rank)."""
    scores: dict[str, float] = {}
    for rank, item in enumerate(left, start=1):
        scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    for rank, item in enumerate(right, start=1):
        scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda item: scores[item], reverse=True)


def _content_tokens(query: str) -> set[str]:
    return {token for token in tokenize(query) if token not in STOPWORDS}


def _identifier_tokens(query: str) -> set[str]:
    """Codes such as CANARY-PDF-8841. A short token like Q4 is not one."""
    found = set()
    for token in tokenize(query):
        if not any(character.isdigit() for character in token):
            continue
        if "-" in token or "_" in token or len(token) >= 8:
            found.add(token)
    return found


def _public(chunk: dict) -> dict:
    item = {
        "chunk_id": chunk["chunk_id"],
        "document_id": chunk["document_id"],
        "filename": chunk["filename"],
        "location": chunk["location"],
        "chunk_sha256": chunk["chunk_sha256"],
        "text": chunk["text"],
    }
    return item


def _fit_budget(ranked: list[dict], top_k: int) -> list[dict]:
    chosen: list[dict] = []
    used = 0
    for item in ranked:
        if len(chosen) >= top_k:
            break
        text = item.get("text") or ""
        if chosen and used + len(text) > CONTEXT_CHAR_BUDGET:
            break
        chosen.append(item)
        used += len(text)
    return chosen


def _bm25_order(query_tokens: list[str], chunks: list[dict], drop_stopwords: bool) -> list[tuple[int, float, int]]:
    corpus = [tokenize(chunk["text"]) for chunk in chunks]
    safe = [tokens or ["__empty__"] for tokens in corpus]
    model = BM25Okapi(safe)
    scores = model.get_scores(query_tokens)
    query_set = set(query_tokens)
    if drop_stopwords:
        query_set = {token for token in query_set if token not in STOPWORDS}
    ranked: list[tuple[int, float, int]] = []
    for index, tokens in enumerate(safe):
        overlap = len(query_set.intersection(tokens))
        bm25 = float(scores[index])
        if overlap <= 0 and bm25 <= 0:
            continue
        if drop_stopwords and overlap <= 0:
            continue
        ranked.append((overlap, bm25, index))
    ranked.sort(reverse=True)
    return ranked


def _rank_bm25(query: str, chunks: list[dict], top_k: int) -> list[dict]:
    if not chunks or top_k <= 0:
        return []
    query_tokens = tokenize(query)
    ordered = _bm25_order(query_tokens, chunks, drop_stopwords=False)
    ranked = []
    for overlap, bm25, index in ordered:
        item = _public(chunks[index])
        score = round(bm25 if bm25 > 0 else float(overlap), 6)
        item["retrieval_mode"] = "bm25"
        item["score"] = score
        item["bm25_score"] = score
        item["semantic_score"] = 0.0
        ranked.append(item)
        if len(ranked) >= top_k:
            break
    return _fit_budget(ranked, top_k)


def _rank_hybrid(query: str, chunks: list[dict], top_k: int) -> list[dict]:
    idents = _identifier_tokens(query)
    if idents:
        exact = [chunk for chunk in chunks if idents.intersection(tokenize(chunk["text"]))]
        if not exact:
            return []
        chunks = exact
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    query_tokens = tokenize(query)
    bm25_rows = _bm25_order(query_tokens, chunks, drop_stopwords=True)
    bm25_ids = [chunks[index]["chunk_id"] for _overlap, _bm25, index in bm25_rows]
    bm25_values = {
        chunks[index]["chunk_id"]: (bm25 if bm25 > 0 else float(overlap))
        for overlap, bm25, index in bm25_rows
    }

    vectors = []
    vector_ids = []
    for chunk in chunks:
        vector = vector_from_blob(chunk.get("embedding"))
        if vector is None or vector.shape != (384,):
            continue
        vectors.append(vector)
        vector_ids.append(chunk["chunk_id"])
    semantic_values: dict[str, float] = {}
    cosine_ids: list[str] = []
    if vectors:
        matrix = np.vstack(vectors)
        query_vector = embed_query(query)
        scores = matrix @ query_vector
        order = np.argsort(-scores)
        for position in order:
            chunk_id = vector_ids[int(position)]
            cosine_ids.append(chunk_id)
            semantic_values[chunk_id] = float(scores[int(position)])

    fused_ids = rrf_fuse(bm25_ids, cosine_ids, RRF_K)
    if not fused_ids:
        return []
    rrf_scores: dict[str, float] = {}
    for rank, chunk_id in enumerate(bm25_ids, start=1):
        rrf_scores[chunk_id] = rrf_scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    for rank, chunk_id in enumerate(cosine_ids, start=1):
        rrf_scores[chunk_id] = rrf_scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)

    ranked = []
    for chunk_id in fused_ids:
        item = _public(by_id[chunk_id])
        item["retrieval_mode"] = "hybrid"
        item["score"] = round(rrf_scores.get(chunk_id, 0.0), 6)
        item["bm25_score"] = round(bm25_values.get(chunk_id, 0.0), 6)
        item["semantic_score"] = round(semantic_values.get(chunk_id, 0.0), 6)
        ranked.append(item)
    return _fit_budget(ranked, top_k)


def rank_chunks(query: str, chunks: list[dict], top_k: int) -> tuple[list[dict], str]:
    if embeddings_enabled() and model_available():
        try:
            return _rank_hybrid(query, chunks, top_k), "hybrid"
        except Exception:
            return _rank_bm25(query, chunks, top_k), "bm25"
    return _rank_bm25(query, chunks, top_k), "bm25"
