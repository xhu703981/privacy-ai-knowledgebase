"""Measure vault retrieval on 5,000 synthetic chunks.

Creates a temporary SQLCipher vault, inserts the chunks, then times cold and warm queries.
Cold queries drop the in-memory BM25 index first. Warm queries reuse it.
Prints percentiles, RSS, and the machine CPU and RAM. Does not write the index to disk.
"""

from __future__ import annotations

import math
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kb-vault" / "src"))

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("ENABLE_LOCAL_EMBEDDINGS", "true")
os.environ.setdefault("FASTEMBED_CACHE_PATH", str(ROOT / "kb-vault" / "models"))
os.environ.setdefault("LOCAL_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
os.environ.setdefault("RETRIEVAL_MIN_COSINE", "0.50")

from kb_vault.embed import model_available  # noqa: E402
from kb_vault.retrieve import drop_bm25_cache, rank_chunks  # noqa: E402
from kb_vault.store import Vault  # noqa: E402

CHUNK_COUNT = 5000
COLD_SAMPLES = 20
WARM_SAMPLES = 100
QUERY = "indemnification terms for account 7"


def rss_kib() -> int:
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


def peak_rss_kib() -> int:
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def percentile(samples: list[float], pct: float) -> float:
    ordered = sorted(samples)
    rank = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[min(rank, len(ordered) - 1)]


def machine() -> tuple[str, int, int]:
    model = "unknown"
    for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
            break
    mem_kib = 0
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemTotal:"):
            mem_kib = int(line.split()[1])
            break
    return model, os.cpu_count() or 0, mem_kib


def unit_vector(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    row = rng.standard_normal(384).astype(np.float32)
    norm = float(np.linalg.norm(row))
    row /= max(norm, 1e-12)
    return row.tobytes()


def insert_chunks(vault: Vault) -> None:
    conn = vault._require()
    for index in range(CHUNK_COUNT):
        text = f"policy clause {index} reference CODE-{index:05d} indemnification terms for account {index % 50}"
        conn.execute(
            """
            INSERT INTO chunks
              (id, document_id, workspace_id, chunk_index, location, text, chunk_sha256, embedding)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"chunk-{index}",
                "bench-doc",
                "general",
                index,
                f"line {index}",
                text,
                f"{index:064x}",
                unit_vector(index),
            ),
        )
    conn.execute(
        """
        INSERT INTO documents
          (id, workspace_id, filename, doc_sha256, byte_length, chunk_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("bench-doc", "general", "bench.txt", "ab" * 32, CHUNK_COUNT, CHUNK_COUNT, "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()


def time_query(vault: Vault, cold: bool) -> float:
    if cold:
        drop_bm25_cache()
    started = time.perf_counter()
    chunks = vault.chunks_for_workspace("general")
    rank_chunks(QUERY, chunks, 4, "general")
    return (time.perf_counter() - started) * 1000


def main() -> int:
    if not model_available():
        print("local embedding model is not on disk", file=sys.stderr)
        return 1
    cpu_model, cpus, mem_kib = machine()
    with tempfile.TemporaryDirectory(prefix="pabr-bench-") as tmp:
        vault = Vault(Path(tmp))
        vault.init("vault-demo-passphrase")
        vault.unlock("vault-demo-passphrase")
        insert_chunks(vault)
        before = rss_kib()
        first_ms = time_query(vault, cold=True)
        after = rss_kib()
        cold = [first_ms]
        cold.extend(time_query(vault, cold=True) for _ in range(COLD_SAMPLES - 1))
        warm = [time_query(vault, cold=False) for _ in range(WARM_SAMPLES)]
        peak = peak_rss_kib()
    print(f"cpu_model {cpu_model}")
    print(f"cpu_count {cpus}")
    print(f"mem_total_kib {mem_kib}")
    print(f"chunks {CHUNK_COUNT}")
    print(f"cold_samples {COLD_SAMPLES}")
    print(f"warm_samples {WARM_SAMPLES}")
    print(f"cold_p50_ms {percentile(cold, 50):.2f}")
    print(f"cold_p99_ms {percentile(cold, 99):.2f}")
    print(f"warm_p50_ms {percentile(warm, 50):.2f}")
    print(f"warm_p99_ms {percentile(warm, 99):.2f}")
    print(f"rss_before_index_kib {before}")
    print(f"rss_after_index_kib {after}")
    print(f"index_rss_delta_kib {after - before}")
    print(f"peak_rss_kib {peak}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
