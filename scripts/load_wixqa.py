#!/usr/bin/env python3
"""Upload the Wix/WixQA corpus through the running kb-vault API.

The vault must already be initialized. This script unlocks it, ensures a
workspace named Wix Help Center, and POSTs each article as a text file.
Chunking and indexing stay inside kb-vault.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "kb-vault" / "src"))

from kb_vault.wixqa import article_bytes, article_filename, iter_corpus  # noqa: E402


def request(method: str, url: str, payload: dict | None = None, token: str | None = None, timeout: int = 60):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Host": "127.0.0.1:8642"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def upload(url: str, token: str, workspace_id: str, filename: str, raw: bytes) -> dict:
    boundary = "----wixqa-boundary"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="workspace_id"\r\n\r\n'
        f"{workspace_id}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + raw + tail
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Host": "127.0.0.1:8642",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_indexed(base: str, token: str, document_id: str) -> dict:
    deadline = time.time() + 180
    last = {}
    while time.time() < deadline:
        last = request("GET", f"{base}/documents/{document_id}/status", token=token)
        if last.get("status") in {"indexed", "embedded", "failed"}:
            return last
        time.sleep(0.2)
    print(f"Timed out waiting for {document_id}: {last}")
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vault", default="http://127.0.0.1:8642")
    parser.add_argument("--passphrase", required=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--corpus", default=str(REPO / "data" / "wixqa" / "wix_kb_corpus.jsonl"))
    args = parser.parse_args()
    corpus = Path(args.corpus)
    if not corpus.is_file():
        print(f"Corpus not found: {corpus}")
        sys.exit(1)
    base = args.vault.rstrip("/")
    try:
        unlocked = request("POST", f"{base}/vault/unlock", {"passphrase": args.passphrase})
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8", errors="replace"))
        sys.exit(1)
    token = unlocked["token"]
    workspaces = request("GET", f"{base}/workspaces", token=token)["workspaces"]
    workspace_id = next((item["id"] for item in workspaces if item["name"] == "Wix Help Center"), None)
    if workspace_id is None:
        created = request("POST", f"{base}/workspaces", {"name": "Wix Help Center"}, token=token)
        workspace_id = created["id"]
    pending = []
    for seen, record in enumerate(iter_corpus(corpus), start=1):
        if args.limit is not None and seen > args.limit:
            break
        raw = article_bytes(record)
        article_id = str(record.get("id") or "")
        if not article_id or not raw.strip():
            continue
        stored = upload(f"{base}/documents", token, workspace_id, article_filename(article_id), raw)
        pending.append(stored["id"])
        if len(pending) % 200 == 0:
            print(f"  uploaded {len(pending)}", flush=True)
    ingested = 0
    failed = 0
    chunks = 0
    for document_id in pending:
        status = wait_indexed(base, token, document_id)
        if status.get("status") in {"indexed", "embedded"}:
            ingested += 1
            chunks += int(status.get("chunkCount") or 0)
        else:
            failed += 1
    print(json.dumps({"workspace_id": workspace_id, "ingested": ingested, "failed": failed, "chunks": chunks}))


if __name__ == "__main__":
    main()
