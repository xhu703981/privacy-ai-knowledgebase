#!/usr/bin/env python3
"""Latency bench for two vault commits on this machine.

A is 1aff386 (synchronous ingest). B is 1606175 (staged ingest).
C, the pre-router tree at 7f99489, is not timed. Its vault ingest code matches A.
The router and mock enclave need a browser seal and two extra services.

Embeddings stay off. Set CHUTES_API_KEY to also time a streaming Chutes call.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PY = REPO / "kb-vault" / ".venv" / "bin" / "python"
CORPUS = REPO / "data" / "wixqa" / "wix_kb_corpus.jsonl"
QUESTIONS = REPO / "data" / "wixqa" / "wixqa_expertwritten.jsonl"
PASSPHRASE = "bench-passphrase-1"

VERSIONS = {
    "A": {
        "commit": "1aff38633c23b84ebfa5b45de0f7f2be34f7c43b",
        "label": "synchronous ingestion",
    },
    "B": {
        "commit": "1606175131931cd631014caf6155a1d030f8ceab",
        "label": "staged ingestion",
    },
    "D": {
        "commit": "HEAD",
        "label": "wake, batched index, cached tokens",
    },
}

C_SKIP = {
    "version": "C",
    "commit": "",
    "skipped": True,
    "reason": (
        "7f99489 is the commit before the PR #4 merge. "
        "kb-vault store.py and ingest.py match 1aff386. retrieve.py differs by a comment. "
        "The router and mock enclave are a separate answer path. They need the browser seal, "
        "tee-enclave-mock, and blind-router. That is a second stack, so this bench does not time C. "
        "A vault-only run would repeat A."
    ),
}


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    rank = (len(xs) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return xs[low]
    weight = rank - low
    return xs[low] * (1.0 - weight) + xs[high] * weight


def summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "samples": values,
    }


def machine() -> dict:
    cpu = "unknown"
    mhz = ""
    cores = os.cpu_count()
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
            elif line.startswith("cpu MHz") and not mhz:
                mhz = line.split(":", 1)[1].strip()
    except OSError:
        pass
    mem = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    return {
        "uname": " ".join(os.uname()),
        "cpu": cpu,
        "cpu_mhz": mhz,
        "cores": cores,
        "mem_bytes": mem,
        "python": sys.version.split()[0],
    }


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def resolve_commit(commit: str) -> str:
    return subprocess.check_output(["git", "rev-parse", commit], cwd=REPO, text=True).strip()


def checkout_worktree(commit: str, path: Path) -> Path:
    src = path / "kb-vault" / "src" / "kb_vault" / "main.py"
    if src.is_file():
        return path
    if path.exists():
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(["git", "worktree", "add", "--detach", str(path), commit], cwd=REPO)
    return path


class Server:
    def __init__(self, src: Path, vault_dir: Path):
        self.src = src
        self.vault_dir = vault_dir
        self.port = free_port()
        self.proc: subprocess.Popen | None = None
        self.log_path = vault_dir / "uvicorn.log"

    def start(self) -> None:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["VAULT_DIR"] = str(self.vault_dir)
        env["PORT"] = str(self.port)
        env["ENABLE_LOCAL_EMBEDDINGS"] = "false"
        env["HF_HUB_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        env["PYTHONPATH"] = str(self.src)
        env.pop("CHUTES_API_KEY", None)
        log = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                str(PY),
                "-m",
                "uvicorn",
                "kb_vault.main:app",
                "--app-dir",
                str(self.src),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(self.src.parent),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"vault exited early\n{self.log_path.read_text(encoding='utf-8')[-800:]}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                conn.request("GET", "/health", headers={"Host": f"127.0.0.1:{self.port}"})
                resp = conn.getresponse()
                resp.read()
                if resp.status == 200:
                    conn.close()
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("vault did not open /health")

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


class Api:
    def __init__(self, port: int):
        self.port = port
        self.token = ""
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=180)

    def close(self) -> None:
        self.conn.close()

    def call(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        if headers:
            hdrs.update(headers)
        try:
            self.conn.request(method, path, body=body, headers=hdrs)
            resp = self.conn.getresponse()
            data = resp.read()
            return resp.status, data
        except (http.client.HTTPException, OSError):
            self.conn.close()
            self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=180)
            self.conn.request(method, path, body=body, headers=hdrs)
            resp = self.conn.getresponse()
            data = resp.read()
            return resp.status, data

    def json(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if payload is not None else None
        status, raw = self.call(method, path, body, headers)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw[:200].decode("utf-8", errors="replace")}
        return status, parsed

    def unlock_new(self) -> None:
        status, body = self.json("POST", "/vault/init", {"passphrase": PASSPHRASE})
        if status != 200:
            raise RuntimeError(f"init {status} {body}")
        status, body = self.json("POST", "/vault/unlock", {"passphrase": PASSPHRASE})
        if status != 200 or not body.get("token"):
            raise RuntimeError(f"unlock {status} {body}")
        self.token = body["token"]

    def upload(self, filename: str, raw: bytes) -> tuple[float, int, dict, float]:
        boundary = uuid.uuid4().hex
        payload = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="workspace_id"\r\n\r\n',
                b"general\r\n",
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
                b"Content-Type: text/plain\r\n\r\n",
                raw,
                b"\r\n",
                f"--{boundary}--\r\n".encode(),
            ]
        )
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        started = time.perf_counter()
        status, data = self.call("POST", "/documents", payload, headers)
        elapsed = time.perf_counter() - started
        try:
            parsed = json.loads(data.decode("utf-8"))
        except json.JSONDecodeError:
            parsed = {}
        return elapsed, status, parsed, started

    def retrieve(self, query: str) -> tuple[float, int, dict]:
        started = time.perf_counter()
        status, body = self.json(
            "POST",
            "/retrieve",
            {"workspace_id": "general", "query": query, "top_k": 4},
        )
        return time.perf_counter() - started, status, body


def load_articles(limit: int | None) -> list[tuple[str, bytes]]:
    sys.path.insert(0, str(REPO / "kb-vault" / "src"))
    from kb_vault.wixqa import article_bytes, article_filename, iter_corpus

    rows = []
    for record in iter_corpus(CORPUS):
        raw = article_bytes(record)
        article_id = str(record.get("id") or "").strip()
        if not article_id or not raw.strip():
            continue
        rows.append((article_filename(article_id), raw))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def load_questions(limit: int | None) -> list[str]:
    sys.path.insert(0, str(REPO / "kb-vault" / "src"))
    from kb_vault.wixqa import iter_corpus

    questions = []
    for record in iter_corpus(QUESTIONS):
        text = (record.get("question") or "").strip()
        if text:
            questions.append(text)
        if limit is not None and len(questions) >= limit:
            break
    return questions


def staged_response(body: dict) -> bool:
    return body.get("status") == "stored" and int(body.get("chunkCount") or 0) == 0


def _has_token(body: dict, token: str) -> bool:
    return any(token in (chunk.get("text") or "") for chunk in body.get("chunks") or [])


def wait_searchable(api: Api, token: str, started: float, timeout: float) -> float:
    """Poll BM25 with no sleep. The clock is the upload request start."""
    deadline = started + timeout
    while time.perf_counter() < deadline:
        status, body = api.json("POST", "/retrieve", {"workspace_id": "general", "query": token, "top_k": 4})
        if status == 200 and _has_token(body, token):
            return time.perf_counter() - started
    raise TimeoutError(f"search did not return {token}")


def measure_upload(api: Api, base: bytes, repeats: int) -> dict:
    ack = []
    searchable = []
    staged = None
    # Warmup. Unique bytes so B does not dedup the timed uploads.
    warm = base + b"\nBENCHTOKEN-warmup\n"
    elapsed, status, body, started = api.upload("bench-warmup.txt", warm)
    if status != 200:
        raise RuntimeError(f"warmup upload {status} {body}")
    staged = staged_response(body)
    if staged:
        wait_searchable(api, "BENCHTOKEN-warmup", started, 60)
    elif not _has_token(api.retrieve("BENCHTOKEN-warmup")[2], "BENCHTOKEN-warmup"):
        raise RuntimeError("warmup document was not searchable")
    for index in range(repeats):
        token = f"BENCHTOKEN-run-{index}-{uuid.uuid4().hex[:8]}"
        raw = base + f"\n{token}\n".encode("utf-8")
        filename = f"bench-run-{index}.txt"
        one, status, body, started = api.upload(filename, raw)
        if status != 200:
            raise RuntimeError(f"upload {status} {body}")
        ack.append(one * 1000.0)
        if staged_response(body):
            searchable.append(wait_searchable(api, token, started, 60) * 1000.0)
        else:
            searchable.append(one * 1000.0)
            if not _has_token(api.retrieve(token)[2], token):
                raise RuntimeError(f"{token} was not searchable after the sync response")
    return {
        "staged": staged,
        "repeats": repeats,
        "warmup_runs": 1,
        "upload_bytes": len(base) + len(token) + 2,
        "percentile": "linear interpolation, rank=(n-1)*p/100",
        "upload_ack_ms": summary(ack),
        "searchable_ms": summary(searchable),
        "searchable_note": (
            "Same number as upload ack. The sync handler returns after the chunks are committed."
            if not staged
            else "Clock starts when the upload request is sent and stops when BM25 returns the token. No sleep in the poll."
        ),
    }


def measure_bulk(api: Api, articles: list[tuple[str, bytes]]) -> dict:
    started = time.perf_counter()
    ok = 0
    failed = 0
    ids = []
    for filename, raw in articles:
        _elapsed, status, body, _started = api.upload(filename, raw)
        if status == 200 and body.get("id"):
            ok += 1
            ids.append(body["id"])
        else:
            failed += 1
        if (ok + failed) % 200 == 0:
            print(f"  uploaded {ok + failed}/{len(articles)}", flush=True)
    # Staged builds finish after the HTTP response. Poll until each doc leaves "stored".
    pending = list(ids)
    deadline = time.perf_counter() + max(120.0, 0.5 * len(articles))
    staged_wait = False
    while pending and time.perf_counter() < deadline:
        status, body = api.json("GET", "/documents?workspace_id=general")
        if status != 200:
            time.sleep(0.05)
            continue
        by_id = {item["id"]: item for item in body.get("documents") or []}
        still = []
        for document_id in pending:
            item = by_id.get(document_id) or {}
            state = item.get("status")
            if state is None:
                # Version A has no status field. A 200 upload is already searchable.
                continue
            staged_wait = True
            if state in {"indexed", "embedded", "failed"}:
                if state == "failed":
                    failed += 1
                    ok -= 1
                continue
            still.append(document_id)
        pending = still
        if pending:
            time.sleep(0.05)
    wall = time.perf_counter() - started
    if pending:
        raise TimeoutError(f"{len(pending)} documents were still ingesting after {wall:.1f}s")
    return {
        "docs": len(articles),
        "searchable": ok,
        "failed": failed,
        "wall_s": wall,
        "docs_per_min": (ok / wall) * 60.0 if wall else 0.0,
        "waited_for_worker": staged_wait,
    }


def measure_queries(api: Api, questions: list[str], passes: int) -> dict:
    def pass_once() -> list[float]:
        samples = []
        for question in questions:
            elapsed, status, _body = api.retrieve(question)
            if status != 200:
                raise RuntimeError(f"retrieve {status}")
            samples.append(elapsed * 1000.0)
        return samples

    print(f"  query warmup {len(questions)}", flush=True)
    cold = pass_once()
    warm: list[float] = []
    pass_p50 = []
    for index in range(passes):
        print(f"  query pass {index + 1}/{passes}", flush=True)
        one = pass_once()
        warm.extend(one)
        pass_p50.append(percentile(one, 50) or 0.0)
    return {
        "questions": len(questions),
        "passes": passes,
        "warmup_passes": 1,
        "cache": "Scored passes reuse the in-process BM25 index built on the warmup pass. Each call still reads chunks from SQLCipher.",
        "warmup_first_ms": cold[0] if cold else None,
        "warmup_p50_ms": percentile(cold, 50),
        "pass_p50_ms": summary(pass_p50),
        "retrieval_ms": summary(warm),
    }


def chutes_times(question: str, passage: str) -> dict | None:
    key = (os.environ.get("CHUTES_API_KEY") or "").strip()
    if not key:
        return None
    payload = json.dumps(
        {
            "model": os.environ.get("CHUTES_MODEL") or "google/gemma-4-31B-turbo-TEE",
            "stream": True,
            "messages": [
                {"role": "system", "content": "Answer from the passage."},
                {"role": "user", "content": f"Passage:\n{passage}\n\nQuestion: {question}"},
            ],
        }
    ).encode("utf-8")
    base = (os.environ.get("CHUTES_BASE_URL") or "https://llm.chutes.ai").rstrip("/")
    import urllib.request

    req = urllib.request.Request(
        f"{base}/v1/chat/completions",
        data=payload,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    started = time.perf_counter()
    first = None
    with urllib.request.urlopen(req, timeout=120) as resp:
        while True:
            line = resp.readline()
            if not line:
                break
            if first is None and b'"content"' in line and b"[DONE]" not in line:
                first = time.perf_counter() - started
    end = time.perf_counter() - started
    return {"e2e_ms": end * 1000.0, "ttft_ms": None if first is None else first * 1000.0}


def measure_chutes(questions: list[str]) -> dict:
    if not (os.environ.get("CHUTES_API_KEY") or "").strip():
        return {"measured": False, "reason": "CHUTES_API_KEY is not set"}
    # One warmup call, then 5 questions, one call each.
    chutes_times(questions[0], "warmup passage")
    e2e = []
    ttft = []
    for question in questions[:5]:
        row = chutes_times(question, "Guests RSVP from the event page.")
        if row is None:
            break
        e2e.append(row["e2e_ms"])
        if row["ttft_ms"] is not None:
            ttft.append(row["ttft_ms"])
    return {"measured": True, "calls": len(e2e), "e2e_ms": summary(e2e), "ttft_ms": summary(ttft)}


def quality(src: Path) -> dict:
    script = r"""
import json, os, sys
from pathlib import Path
os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"
src, corpus, questions_path = sys.argv[1:4]
sys.path.insert(0, src)
import kb_vault.retrieve as retrieve
from kb_vault.retrieve import rank_chunks
from kb_vault.wixqa import article_id_from_filename, chunks_from_records, iter_corpus
retrieve.CONTEXT_CHAR_BUDGET = 10**9
chunks = chunks_from_records(iter_corpus(Path(corpus)))
questions = [r for r in iter_corpus(Path(questions_path)) if r.get("question") and r.get("article_ids")]
recalls = []
reciprocal = []
method = "bm25"
for index, item in enumerate(questions, start=1):
    gold = set(item["article_ids"])
    ranked, method = rank_chunks(item["question"], chunks, 4, "bench-eval")
    found = []
    for chunk in ranked:
        article_id = chunk.get("document_id") or article_id_from_filename(chunk.get("filename") or "")
        if article_id and article_id not in found:
            found.append(article_id)
    hit = 0
    for rank, article_id in enumerate(found, start=1):
        if article_id in gold:
            hit = rank
            break
    recalls.append(1.0 if hit and hit <= 4 else 0.0)
    reciprocal.append(1.0 / hit if hit else 0.0)
    if index % 40 == 0:
        print(f"  quality {index}/{len(questions)}", file=sys.stderr, flush=True)
count = len(questions)
print(json.dumps({
    "method": method,
    "articles": len({c["document_id"] for c in chunks}),
    "chunks": len(chunks),
    "questions": count,
    "k": 4,
    "hits": int(sum(recalls)),
    "recall_at_4": (sum(recalls) / count) if count else 0.0,
    "mrr": (sum(reciprocal) / count) if count else 0.0,
    "embeddings": False,
}))
"""
    proc = subprocess.run(
        [str(PY), "-c", script, str(src), str(CORPUS), str(QUESTIONS)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:] or proc.stdout[-800:])
    if proc.stderr:
        print(proc.stderr, end="", file=sys.stderr)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def onnx_present() -> bool:
    roots = [REPO / "kb-vault" / "models", Path(os.environ.get("FASTEMBED_CACHE_PATH") or "/app/models")]
    for root in roots:
        if root.is_dir() and any(root.rglob("*.onnx")):
            # The runtime wheel ships tiny demo onnx files. Ignore those.
            if "site-packages" in str(root):
                continue
            return True
    return False


def run_version(
    version: str,
    worktree: Path,
    articles: list[tuple[str, bytes]],
    questions: list[str],
    skip_quality: bool,
    skip_query: bool,
    timed_runs: int,
) -> dict:
    src = worktree / "kb-vault" / "src"
    info = machine()
    commit = resolve_commit(VERSIONS[version]["commit"])
    base = articles[0][1]
    upload = None
    bulk_walls = []
    bulk_rates = []
    bulk_meta = None
    queries = None
    root = Path(f"/tmp/kb-bench-{version}")
    if root.exists():
        shutil.rmtree(root)
    server = Server(src, root / "vault-micro")
    server.start()
    api = Api(server.port)
    try:
        api.unlock_new()
        print(f"[{version}] upload ack and searchable", flush=True)
        upload = measure_upload(api, base, timed_runs)
    finally:
        api.close()
        server.stop()

    for run in range(timed_runs + 1):
        vault_dir = root / f"vault-bulk-{run}"
        server = Server(src, vault_dir)
        server.start()
        api = Api(server.port)
        try:
            api.unlock_new()
            if run == 0:
                print(f"[{version}] bulk warmup {len(articles)} docs", flush=True)
                measure_bulk(api, articles)
            else:
                print(f"[{version}] bulk run {run}/{timed_runs} {len(articles)} docs", flush=True)
                row = measure_bulk(api, articles)
                bulk_walls.append(row["wall_s"])
                bulk_rates.append(row["docs_per_min"])
                bulk_meta = row
                if run == timed_runs and not skip_query:
                    print(f"[{version}] query latency {len(questions)} questions x {timed_runs}", flush=True)
                    queries = measure_queries(api, questions, timed_runs)
        finally:
            api.close()
            server.stop()

    chutes = measure_chutes(questions)
    qual = None
    if not skip_quality:
        print(f"[{version}] recall on full corpus", flush=True)
        qual = quality(src)
    return {
        "version": version,
        "label": VERSIONS[version]["label"],
        "commit": None if version == "D" else commit,
        "parent": commit if version == "D" else None,
        "skipped": False,
        "note": "Vault code is the working tree committed with this file." if version == "D" else None,
        "machine": info,
        "embeddings": {
            "measured": False,
            "reason": "No BAAI/bge-small-en-v1.5 ONNX file on this machine. ENABLE_LOCAL_EMBEDDINGS=false.",
        },
        "chutes": chutes,
        "upload": upload,
        "percentile": "linear interpolation, rank=(n-1)*p/100",
        "bulk": {
            "docs": len(articles),
            "corpus": (
                f"first {len(articles)} non-empty rows of data/wixqa/wix_kb_corpus.jsonl"
                if len(articles) != 6221
                else "all 6221 non-empty WixQA articles"
            ),
            "warmup_runs": 1,
            "wall_s": summary(bulk_walls),
            "docs_per_min": summary(bulk_rates),
            "last_run": {k: bulk_meta[k] for k in ("searchable", "failed", "waited_for_worker") if bulk_meta},
        },
        "query": queries,
        "quality": qual,
    }


def fmt(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def markdown_table(rows: list[dict]) -> str:
    headers = ["Metric"] + [row["version"] for row in rows]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]

    def cell(row: dict, path: tuple, digits: int = 1) -> str:
        cur = row
        for key in path:
            if not isinstance(cur, dict) or key not in cur:
                return "n/a"
            cur = cur[key]
        if isinstance(cur, float):
            return fmt(cur, digits)
        if cur is None:
            return "n/a"
        return str(cur)

    specs = [
        ("Upload ack p50 (ms)", ("upload", "upload_ack_ms", "p50"), 1),
        ("Upload ack p95 (ms)", ("upload", "upload_ack_ms", "p95"), 1),
        ("Time to searchable p50 (ms)", ("upload", "searchable_ms", "p50"), 1),
        ("Time to searchable p95 (ms)", ("upload", "searchable_ms", "p95"), 1),
        ("Time to embedded", None, 1),
        ("Bulk wall p50 (s)", ("bulk", "wall_s", "p50"), 2),
        ("Bulk wall p95 (s)", ("bulk", "wall_s", "p95"), 2),
        ("Bulk docs/min p50", ("bulk", "docs_per_min", "p50"), 1),
        ("Bulk docs/min p95", ("bulk", "docs_per_min", "p95"), 1),
        ("Query retrieval p50 (ms)", ("query", "retrieval_ms", "p50"), 1),
        ("Query retrieval p95 (ms)", ("query", "retrieval_ms", "p95"), 1),
        ("Chutes e2e p50 (ms)", ("chutes", "e2e_ms", "p50"), 1),
        ("Chutes TTFT p50 (ms)", ("chutes", "ttft_ms", "p50"), 1),
        ("Recall@4", ("quality", "recall_at_4"), 3),
        ("MRR", ("quality", "mrr"), 3),
    ]
    for label, path, digits in specs:
        cols = [label]
        for row in rows:
            if row.get("skipped"):
                cols.append("skipped")
            elif path is None:
                cols.append("skipped")
            elif path[0] == "chutes" and not (row.get("chutes") or {}).get("measured"):
                cols.append("not measured")
            else:
                cols.append(cell(row, path, digits))
        lines.append("| " + " | ".join(cols) + " |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--versions", default="A,B")
    parser.add_argument("--runs", type=int, default=5, help="Timed repeats after one warmup")
    parser.add_argument("--bulk-docs", type=int, default=0, help="0 means every non-empty WixQA article")
    parser.add_argument("--question-limit", type=int, default=0, help="0 means all 200 expert questions")
    parser.add_argument("--skip-quality", action="store_true")
    parser.add_argument("--skip-query", action="store_true")
    parser.add_argument("--worktree-dir", default="/tmp/kb-bench-wt")
    parser.add_argument("--out-dir", default=str(REPO / "data" / "bench"))
    parser.add_argument("--report", nargs="*", help="Print a markdown table for these JSON files")
    args = parser.parse_args()

    if args.report is not None:
        rows = [json.loads(Path(path).read_text(encoding="utf-8")) for path in args.report]
        print(markdown_table(rows), end="")
        return

    if not PY.is_file():
        raise SystemExit(f"Missing {PY}. Install kb-vault/.venv first.")
    if not CORPUS.is_file() or not QUESTIONS.is_file():
        raise SystemExit("Missing WixQA files under data/wixqa/")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    limit = args.bulk_docs or None
    qlimit = args.question_limit or None
    articles = load_articles(limit)
    questions = load_questions(qlimit)
    print(f"articles={len(articles)} questions={len(questions)} onnx={onnx_present()}", flush=True)

    c_commit = resolve_commit("7f99489")
    skipped = dict(C_SKIP)
    skipped["commit"] = c_commit
    (out_dir / "latency_C.json").write_text(json.dumps(skipped, indent=2) + "\n", encoding="utf-8")

    written = []
    for version in [part.strip() for part in args.versions.split(",") if part.strip()]:
        if version not in VERSIONS:
            raise SystemExit(f"Unknown version {version}")
        wt = REPO if version == "D" else checkout_worktree(VERSIONS[version]["commit"], Path(args.worktree_dir) / version)
        # runs argument is the timed count. measure_bulk uses the first call as warmup.
        result = run_version(
            version,
            wt,
            articles,
            questions,
            args.skip_quality,
            args.skip_query,
            args.runs,
        )
        if args.skip_query:
            result["query"] = {"measured": False, "reason": "--skip-query"}
        path = out_dir / f"latency_{version}.json"
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        written.append(path)
        print(f"wrote {path}", flush=True)

    rows = [json.loads(path.read_text(encoding="utf-8")) for path in written]
    print(markdown_table(rows), end="")
    print(f"C skipped ({skipped['commit']}): {skipped['reason']}")


if __name__ == "__main__":
    main()
