"""Local ONNX embeddings. Weights are read from disk. This module does not open a network connection."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np

MODEL_NAME = os.environ.get("LOCAL_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5").strip() or "BAAI/bge-small-en-v1.5"
# Bump this when the vector space changes. Retrieval ignores every other version.
EMBEDDING_VERSION = "1"
VECTOR_DIM = 384

_model = None
_lock = threading.Lock()


def embeddings_enabled() -> bool:
    raw = os.environ.get("ENABLE_LOCAL_EMBEDDINGS", "true")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def cache_dir() -> Path:
    configured = os.environ.get("FASTEMBED_CACHE_PATH") or os.environ.get("LOCAL_EMBEDDING_CACHE") or "/app/models"
    return Path(configured)


def model_available() -> bool:
    root = cache_dir()
    if not root.is_dir():
        return False
    return any(root.rglob("*.onnx"))


def _load():
    global _model
    if _model is not None:
        return _model
    with _lock:
        if _model is None:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
            os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
            os.environ.setdefault("FASTEMBED_CACHE_PATH", str(cache_dir()))
            from fastembed import TextEmbedding

            _model = TextEmbedding(
                model_name=MODEL_NAME,
                cache_dir=str(cache_dir()),
                local_files_only=True,
            )
    return _model


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return (matrix / norms).astype(np.float32)


def embed_passages(texts: list[str]) -> list[bytes]:
    if not texts:
        return []
    model = _load()
    rows = np.asarray(list(model.embed(texts)), dtype=np.float32)
    if rows.ndim != 2 or rows.shape[0] != len(texts) or rows.shape[1] != VECTOR_DIM:
        raise RuntimeError("local embedding shape was not float32[384]")
    return [row.tobytes() for row in _normalize(rows)]


def embed_query(text: str) -> np.ndarray:
    model = _load()
    row = np.asarray(list(model.query_embed([text or ""])), dtype=np.float32)
    if row.ndim != 2 or row.shape != (1, VECTOR_DIM):
        raise RuntimeError("local query embedding shape was not float32[384]")
    return _normalize(row)[0]


def vector_from_blob(blob: bytes | None) -> np.ndarray | None:
    if not blob or len(blob) != VECTOR_DIM * 4:
        return None
    return np.frombuffer(blob, dtype=np.float32)
