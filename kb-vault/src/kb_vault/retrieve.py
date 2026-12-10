"""Workspace retrieval. BM25 stays exact for identifiers. Local ONNX cosine joins by RRF when enabled.

The BM25 index for a workspace stays in process memory. It is not written to disk.
Lock, add, delete, and re-ingest drop that workspace entry.
"""

from __future__ import annotations

import os
import re
import threading
from contextvars import ContextVar
from dataclasses import dataclass

import numpy as np
from rank_bm25 import BM25Okapi

from . import embed as embed_mod
from .embed import embed_query, embeddings_enabled, model_available, vector_from_blob

TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
# A total passage budget keeps the prompt sent to Chutes a bounded size.
CONTEXT_CHAR_BUDGET = 1600
RRF_K = 60
# Dense cosine is the normalized dot product of BAAI/bge-small-en-v1.5.
# 0.50 sits under the indemnification paraphrase. That pair scores 0.5156 on bge-small-en-v1.5.
DEFAULT_MIN_COSINE = 0.50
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


@dataclass
class _Bm25Entry:
    chunk_ids: tuple[str, ...]
    model: BM25Okapi
    tokens: list[list[str]]
    generation: tuple[int, int]


_cache_lock = threading.Lock()
_cache: dict[str, _Bm25Entry] = {}
_global_generation = 0
_workspace_generation: dict[str, int] = {}
_hits = 0
_misses = 0
_filter_var: ContextVar[dict] = ContextVar(
    "retrieval_filter",
    default={"min_cosine": DEFAULT_MIN_COSINE, "filtered_chunks": 0},
)


def min_cosine() -> float:
    raw = os.environ.get("RETRIEVAL_MIN_COSINE", str(DEFAULT_MIN_COSINE))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_MIN_COSINE
    if value != value or value in {float("inf"), float("-inf")}:
        return DEFAULT_MIN_COSINE
    return value


def retrieval_counters() -> dict[str, int]:
    with _cache_lock:
        return {"hits": _hits, "misses": _misses, "entries": len(_cache)}


def reset_retrieval_counters() -> None:
    global _hits, _misses
    with _cache_lock:
        _hits = 0
        _misses = 0


def cached_workspaces() -> set[str]:
    with _cache_lock:
        return set(_cache)


def invalidate_bm25(workspace_id: str | None = None) -> None:
    """Drop one workspace index, or every index when workspace_id is None."""
    global _global_generation
    with _cache_lock:
        if workspace_id is None:
            _cache.clear()
            _global_generation += 1
            return
        _cache.pop(workspace_id, None)
        _workspace_generation[workspace_id] = _workspace_generation.get(workspace_id, 0) + 1


def drop_bm25_cache() -> None:
    """Lock path. A locked vault does not keep a decrypted index."""
    invalidate_bm25(None)


def last_retrieval_filter() -> dict:
    current = _filter_var.get()
    return {"min_cosine": current["min_cosine"], "filtered_chunks": current["filtered_chunks"]}


def _remember_filter(filtered_chunks: int) -> None:
    _filter_var.set({"min_cosine": min_cosine(), "filtered_chunks": filtered_chunks})


def _stamp(workspace_id: str) -> tuple[int, int]:
    return (_global_generation, _workspace_generation.get(workspace_id, 0))


def _tokenized(chunks: list[dict]) -> list[list[str]]:
    return [tokenize(chunk["text"]) or ["__empty__"] for chunk in chunks]


def _bm25_for(workspace_id: str | None, chunks: list[dict]) -> tuple[BM25Okapi, list[list[str]]]:
    global _hits, _misses
    # A warm query on 22,336 chunks spent 0.805s in tokenize and 0.044s in get_scores.
    # Check the cache before tokenizing. The hit path must not walk the corpus text.
    if not workspace_id:
        tokens = _tokenized(chunks)
        return BM25Okapi(tokens), tokens
    chunk_ids = tuple(chunk["chunk_id"] for chunk in chunks)
    with _cache_lock:
        stamp = _stamp(workspace_id)
        cached = _cache.get(workspace_id)
        if cached is not None and cached.chunk_ids == chunk_ids and cached.generation == stamp:
            _hits += 1
            return cached.model, cached.tokens
    tokens = _tokenized(chunks)
    model = BM25Okapi(tokens)
    with _cache_lock:
        if _stamp(workspace_id) != stamp:
            _misses += 1
            return model, tokens
        _cache[workspace_id] = _Bm25Entry(chunk_ids, model, tokens, stamp)
        _misses += 1
    return model, tokens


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


def _accepted_vector(chunk: dict):
    """Use a vector only when it was built by the current model and version."""
    model = chunk.get("embedding_model")
    version = chunk.get("embedding_version")
    if model is not None or version is not None:
        if model != embed_mod.MODEL_NAME or version != embed_mod.EMBEDDING_VERSION:
            return None
    return vector_from_blob(chunk.get("embedding"))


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


def _bm25_order(
    query_tokens: list[str],
    chunks: list[dict],
    drop_stopwords: bool,
    workspace_id: str | None,
) -> list[tuple[int, float, int]]:
    model, safe = _bm25_for(workspace_id, chunks)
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


def _rank_bm25(query: str, chunks: list[dict], top_k: int, workspace_id: str | None) -> list[dict]:
    if not chunks or top_k <= 0:
        return []
    query_tokens = tokenize(query)
    ordered = _bm25_order(query_tokens, chunks, drop_stopwords=False, workspace_id=workspace_id)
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


def _rank_hybrid(query: str, chunks: list[dict], top_k: int, workspace_id: str | None) -> tuple[list[dict], int]:
    idents = _identifier_tokens(query)
    index_workspace = workspace_id
    if idents:
        exact = [chunk for chunk in chunks if idents.intersection(tokenize(chunk["text"]))]
        if not exact:
            return [], 0
        chunks = exact
        # A subset must not replace the workspace index.
        index_workspace = None
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    query_tokens = tokenize(query)
    bm25_rows = _bm25_order(query_tokens, chunks, drop_stopwords=True, workspace_id=index_workspace)
    bm25_ids = [chunks[index]["chunk_id"] for _overlap, _bm25, index in bm25_rows]
    bm25_values = {
        chunks[index]["chunk_id"]: (bm25 if bm25 > 0 else float(overlap))
        for overlap, bm25, index in bm25_rows
    }

    vectors = []
    vector_ids = []
    for chunk in chunks:
        vector = _accepted_vector(chunk)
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

    threshold = min_cosine()
    below: set[str] = set()
    for chunk_id in set(bm25_ids) | set(cosine_ids):
        score = semantic_values.get(chunk_id)
        if score is not None and score < threshold:
            below.add(chunk_id)
    bm25_ids = [chunk_id for chunk_id in bm25_ids if chunk_id not in below]
    cosine_ids = [chunk_id for chunk_id in cosine_ids if chunk_id not in below]
    fused_ids = rrf_fuse(bm25_ids, cosine_ids, RRF_K)
    if not fused_ids:
        return [], len(below)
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
    return _fit_budget(ranked, top_k), len(below)


def rank_chunks(query: str, chunks: list[dict], top_k: int, workspace_id: str | None = None) -> tuple[list[dict], str]:
    if embeddings_enabled() and model_available():
        try:
            ranked, filtered = _rank_hybrid(query, chunks, top_k, workspace_id)
            _remember_filter(filtered)
            return ranked, "hybrid"
        except Exception:
            _remember_filter(0)
            return _rank_bm25(query, chunks, top_k, workspace_id), "bm25"
    _remember_filter(0)
    return _rank_bm25(query, chunks, top_k, workspace_id), "bm25"
