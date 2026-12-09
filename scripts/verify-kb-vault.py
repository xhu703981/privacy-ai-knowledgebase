#!/usr/bin/env python3
"""Empirical checks for the local encrypted knowledge base.

Prints PASS or FAIL. A FAIL exits non-zero. This does not call a model API.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import fitz
from docx import Document
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
VAULT = os.environ.get("VAULT_URL", "http://127.0.0.1:8642").rstrip("/")
VAULT_DIR = Path(os.environ.get("VAULT_DIR", ROOT / "data" / "vault"))
PASSPHRASE = "vault-demo-passphrase"
CANARIES = (
    "CANARY-PDF-8841",
    "CANARY-DOCX-3317",
    "CANARY-XLSX-9920",
    "CANARY-FINANCE-5501",
)
CONTENT_MARKERS = CANARIES + (
    "retention clause",
    "Q4_Budget",
    "acme-policy.pdf",
    "acme-contract.docx",
    "q4-budget.xlsx",
    "finance-note.txt",
)

CLAUSE_MARKERS = (
    "indemnification",
    "250,000",
    "Clause 9.2",
    "indemnification.txt",
    "CANARY-PDF-8841",
    "CANARY-DOCX-3317",
    "CANARY-XLSX-9920",
    "CANARY-FINANCE-5501",
)
TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")

failures = 0
SESSION = {"token": ""}


def re_tokens(text: str) -> list[str]:
    return [match.group(0).lower() for match in TOKEN.finditer(text)]


def read_vault_pid() -> int | None:
    path = ROOT / ".run" / "vault.pid"
    if not path.is_file():
        return None
    try:
        return int(path.read_text().strip())
    except ValueError:
        return None


def remote_established(pid: int) -> list[str]:
    """Sockets owned by this process. /proc/net/tcp lists the whole namespace, so match inodes."""
    inodes = set()
    fd_dir = Path(f"/proc/{pid}/fd")
    if not fd_dir.is_dir():
        return ["vault-pid-missing"]
    for entry in fd_dir.iterdir():
        try:
            target = os.readlink(entry)
        except OSError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            inodes.add(target[len("socket:[") : -1])
    found = []
    for kind in ("tcp", "tcp6"):
        path = Path(f"/proc/{pid}/net/{kind}")
        if not path.is_file():
            continue
        for line in path.read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "01" or parts[9] not in inodes:
                continue
            remote = parts[2]
            ip_hex = remote.split(":", 1)[0]
            if ip_hex in {"00000000", "0100007F", "00000000000000000000000001000000"}:
                continue
            if set(ip_hex) <= {"0"}:
                continue
            found.append(f"{kind}:{remote}")
    return found


def leaked_markers(markers: tuple[str, ...]) -> list[str]:
    leaked = []
    if not VAULT_DIR.is_dir():
        return ["vault-dir-missing"]
    for path in VAULT_DIR.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        for marker in markers:
            if marker.encode() in data:
                leaked.append(f"{path.relative_to(VAULT_DIR)}:{marker}")
    return leaked


def bm25_fallback_ok() -> bool:
    env = os.environ.copy()
    env["ENABLE_LOCAL_EMBEDDINGS"] = "false"
    env["HF_HUB_OFFLINE"] = "1"
    env["PYTHONPATH"] = str(ROOT / "kb-vault" / "src")
    script = """
from kb_vault.retrieve import rank_chunks, retrieval_method
assert retrieval_method() == "bm25"
chunks = [
    {"chunk_id": "a", "document_id": "d", "filename": "note.txt", "location": "line 1", "chunk_sha256": "aa", "text": "Policy reference code CANARY-PDF-8841 is the retention clause.", "embedding": None},
    {"chunk_id": "b", "document_id": "d", "filename": "other.txt", "location": "line 1", "chunk_sha256": "bb", "text": "Wednesday the cafeteria serves stew.", "embedding": None},
]
ranked, method = rank_chunks("CANARY-PDF-8841", chunks, 4)
assert method == "bm25" and ranked and "CANARY-PDF-8841" in ranked[0]["text"]
assert ranked[0]["retrieval_mode"] == "bm25" and ranked[0]["semantic_score"] == 0.0
print("bm25-ok")
"""
    proc = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT, capture_output=True, text=True)
    return proc.returncode == 0 and "bm25-ok" in proc.stdout


def offline_embed_probe() -> tuple[bool, str]:
    env = os.environ.copy()
    env["ENABLE_LOCAL_EMBEDDINGS"] = "true"
    env["HF_HUB_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["FASTEMBED_CACHE_PATH"] = str(ROOT / "kb-vault" / "models")
    env["LOCAL_EMBEDDING_MODEL"] = "BAAI/bge-small-en-v1.5"
    env["PYTHONPATH"] = str(ROOT / "kb-vault" / "src")
    script = """
import socket
import ssl  # import before connect is patched; SSLSocket subclasses socket.socket
def blocked(self, address):
    raise OSError("network blocked")
socket.socket.connect = blocked
socket.create_connection = blocked
from kb_vault.embed import embed_query
vec = embed_query("maximum financial payout exposure")
assert vec.shape == (384,)
print("offline-ok")
"""
    proc = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode == 0 and "offline-ok" in proc.stdout:
        return True, "local-onnx"
    detail = (proc.stderr or proc.stdout)[-240:].replace("\n", " ")
    return False, detail


def reindex_probe() -> tuple[bool, str]:
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["FASTEMBED_CACHE_PATH"] = str(ROOT / "kb-vault" / "models")
    env["LOCAL_EMBEDDING_MODEL"] = "BAAI/bge-small-en-v1.5"
    env["PYTHONPATH"] = str(ROOT / "kb-vault" / "src")
    script = r"""
import os, shutil
from pathlib import Path
root = Path("/tmp/kb-vault-reindex")
shutil.rmtree(root, ignore_errors=True)
os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
from kb_vault.ingest import parse_upload
from kb_vault.store import Vault
vault = Vault(root)
vault.init("vault-demo-passphrase")
vault.unlock("vault-demo-passphrase")
raw = b"The vendor indemnification ceiling is capped at 250000.\n"
digest, chunks = parse_upload("clause.txt", raw)
vault.add_document("general", "clause.txt", raw, chunks, digest)
vault.process_available()
vault.lock()
os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "true"
vault.unlock("vault-demo-passphrase")
vault.process_available()
rows = vault.chunks_for_workspace("general")
blob = rows[0].get("embedding") if rows else None
vault.lock()
leaked = []
for path in root.rglob("*"):
    if path.is_file() and (b"indemnification" in path.read_bytes() or b"250000" in path.read_bytes()):
        leaked.append(path.name)
print(f"blob={0 if blob is None else len(blob)} leaked={len(leaked)}")
"""
    proc = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT, capture_output=True, text=True)
    ok = proc.returncode == 0 and "blob=1536" in proc.stdout and "leaked=0" in proc.stdout
    detail = proc.stdout.strip() or (proc.stderr or "")[-240:].replace("\n", " ")
    return ok, detail


def report(ok: bool, name: str, detail: str = "") -> None:
    global failures
    line = f"{'PASS' if ok else 'FAIL'} {name}"
    if detail and not ok:
        line = f"{line}: {detail}"
    print(line)
    if not ok:
        failures += 1


def header_value(headers: dict, name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return str(value)
    return ""


def exposes_documents(body: object) -> bool:
    blob = json.dumps(body)
    if "CANARY" in blob or "acme-policy" in blob or "acme-contract" in blob or "q4-budget" in blob:
        return True
    if isinstance(body, dict) and (body.get("documents") or body.get("chunks") or body.get("workspaces")):
        return True
    return False


def _decode_body(text: str):
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}


def exchange(
    method: str,
    path: str,
    payload: dict | None = None,
    raw: bytes | None = None,
    headers: dict | None = None,
    auth: bool = True,
):
    data = raw if raw is not None else (None if payload is None else json.dumps(payload).encode())
    req = urllib.request.Request(VAULT + path, data=data, method=method)
    merged = dict(headers or {})
    if payload is not None and raw is None and "Content-Type" not in merged:
        merged["Content-Type"] = "application/json"
    if auth and SESSION["token"] and "Authorization" not in merged:
        merged["Authorization"] = f"Bearer {SESSION['token']}"
    for key, value in merged.items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            text = response.read().decode()
            return response.status, dict(response.headers), _decode_body(text)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), _decode_body(exc.read().decode())


def request(method: str, path: str, payload: dict | None = None, raw: bytes | None = None, headers: dict | None = None, auth: bool = True):
    status, _headers, body = exchange(method, path, payload, raw, headers, auth)
    return status, body


def wait_ready(document_id: str, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    indexed_at = None
    last: dict = {}
    while time.time() < deadline:
        code, body = request("GET", f"/documents/{document_id}/status")
        last = body if code == 200 and isinstance(body, dict) else {}
        status = last.get("status")
        if status in {"embedded", "failed"}:
            return last
        if status == "indexed":
            if indexed_at is None:
                indexed_at = time.time()
            elif time.time() - indexed_at >= 15:
                return last
        else:
            indexed_at = None
        time.sleep(0.1)
    return last


def upload(workspace_id: str, filename: str, raw: bytes):
    boundary = uuid.uuid4().hex
    body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="workspace_id"\r\n\r\n',
            workspace_id.encode(),
            b"\r\n",
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
            b"Content-Type: application/octet-stream\r\n\r\n",
            raw,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return request("POST", "/documents", raw=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})


def build_fixtures() -> dict[str, bytes]:
    pdf = fitz.open()
    cover = pdf.new_page()
    cover.insert_text((72, 72), "Acme policy cover")
    body = pdf.new_page()
    body.insert_text((72, 72), "Policy reference code CANARY-PDF-8841 is the retention clause.")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    scanned = fitz.open()
    page = scanned.new_page()
    page.draw_rect(fitz.Rect(72, 72, 220, 140), color=(0, 0, 0), fill=(0.15, 0.15, 0.15))
    scanned_bytes = scanned.tobytes()
    scanned.close()
    check = fitz.open(stream=scanned_bytes, filetype="pdf")
    extracted = "".join(item.get_text("text") for item in check)
    check.close()
    if extracted.strip():
        raise SystemExit("scanned fixture unexpectedly contains text")

    doc = Document()
    doc.add_paragraph("The contract clause code is CANARY-DOCX-3317.")
    buffer = io.BytesIO()
    doc.save(buffer)

    book = Workbook()
    sheet = book.active
    sheet.title = "Q4_Budget"
    sheet.append(["Account", "Code", "Amount"])
    sheet.append(["Travel", "CANARY-XLSX-9920", "100"])
    sheet_buffer = io.BytesIO()
    book.save(sheet_buffer)

    samples = ROOT / "samples" / "kb"
    samples.mkdir(parents=True, exist_ok=True)
    files = {
        "acme-policy.pdf": pdf_bytes,
        "scanned-empty.pdf": scanned_bytes,
        "acme-contract.docx": buffer.getvalue(),
        "q4-budget.xlsx": sheet_buffer.getvalue(),
        "finance-note.txt": b"Finance reference code CANARY-FINANCE-5501 is recorded for the Q4 close.\n",
    }
    for name, raw in files.items():
        (samples / name).write_bytes(raw)
    return files


def chunk_hash(document_sha: str, location: str, index: int, text: str) -> str:
    return hashlib.sha256(f"{document_sha}:{location}:{index}:{text}".encode()).hexdigest()


def refuse_model_key() -> None:
    env = os.environ.copy()
    sentinel = "sk-vault-refuse-not-a-real-key"
    env["LLM_API_KEY"] = sentinel
    env["VAULT_DIR"] = "/tmp/kb-vault-refuse"
    env["PYTHONPATH"] = str(ROOT / "kb-vault" / "src")
    proc = subprocess.run(
        [sys.executable, "-c", "import kb_vault.main"],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    combined = proc.stdout + proc.stderr
    ok = proc.returncode == 0 and sentinel not in combined
    report(ok, "startup-does-not-print-a-model-key", combined[-240:].replace("\n", " "))


def compose_binds_loopback() -> bool:
    compose = (ROOT / "docker-compose.yml").read_text()
    vault = '127.0.0.1:${VAULT_PORT:-8642}:8642' in compose
    return vault and "8640" not in compose and "8641" not in compose


def main() -> int:
    files = build_fixtures()
    refuse_model_key()
    report(compose_binds_loopback(), "12-compose-loopback", "the vault publishes on 127.0.0.1 and compose has no router or enclave")

    status, body = request("POST", "/retrieve", {"workspace_id": "legal", "query": "policy", "top_k": 4})
    locked_before = status == 423
    status_doc, _ = request("GET", "/documents")
    locked_before = locked_before and status_doc == 423

    state, state_body = request("GET", "/vault/status")
    if state != 200 or state_body.get("initialized"):
        report(False, "1-lock-enforcement", f"vault was already initialized; reset data/vault before this script ({state_body})")
        return 1
    init_status, init_body = request("POST", "/vault/init", {"passphrase": PASSPHRASE})
    if init_status != 200 or init_body.get("unlocked") is not False:
        report(False, "1-lock-enforcement", f"init did not leave the vault locked: {init_status} {init_body}")
        return 1
    after_init, _ = request("POST", "/retrieve", {"workspace_id": "legal", "query": "policy", "top_k": 4})
    locked_before = locked_before and after_init == 423

    unlock_status, unlock_body = request("POST", "/vault/unlock", {"passphrase": PASSPHRASE}, auth=False)
    token = ""
    if isinstance(unlock_body, dict):
        token = str(unlock_body.pop("token", "") or "")
    SESSION["token"] = token
    if unlock_status != 200 or unlock_body.get("unlocked") is not True or len(token) < 16:
        report(False, "1-lock-enforcement", f"unlock failed: {unlock_status} unlocked={unlock_body.get('unlocked') if isinstance(unlock_body, dict) else None}")
        return 1
    bare_retrieve, bare_retrieve_body = request(
        "POST", "/retrieve", {"workspace_id": "legal", "query": "policy", "top_k": 4}, auth=False
    )
    bare_docs, bare_docs_body = request("GET", "/documents?workspace_id=legal", auth=False)
    query_token, query_token_body = request("GET", f"/documents?workspace_id=legal&token={token}", auth=False)

    before_docs, before_body = request("GET", "/documents?workspace_id=legal")
    before_count = len(before_body.get("documents", [])) if before_docs == 200 else -1
    scan_status, scan_body = upload("legal", "scanned-empty.pdf", files["scanned-empty.pdf"])
    scan_state = wait_ready(scan_body["id"]) if scan_status == 200 and isinstance(scan_body, dict) and scan_body.get("id") else {}
    after_docs, after_body = request("GET", "/documents?workspace_id=legal")
    scan_names = [item.get("filename") for item in after_body.get("documents", [])] if after_docs == 200 else []
    scanned_ok = (
        scan_status == 200
        and scan_state.get("status") == "failed"
        and scan_state.get("error") == "scanned_pdf_unsupported"
        and before_count >= 0
        and "scanned-empty.pdf" in scan_names
    )

    uploaded = {}
    for filename, workspace in (
        ("acme-policy.pdf", "legal"),
        ("acme-contract.docx", "legal"),
        ("q4-budget.xlsx", "finance"),
        ("finance-note.txt", "finance"),
    ):
        code, stored = upload(workspace, filename, files[filename])
        if code == 200 and isinstance(stored, dict) and stored.get("id"):
            ready = wait_ready(stored["id"])
            if ready.get("status") == "failed":
                code = 500
        uploaded[filename] = (code, stored)

    def hit(workspace: str, query: str, canary: str):
        code, payload = request("POST", "/retrieve", {"workspace_id": workspace, "query": query, "top_k": 4})
        chunks = payload.get("chunks", []) if code == 200 else []
        found = next((chunk for chunk in chunks if canary in chunk.get("text", "")), None)
        return code, found, payload.get("method")

    pdf_code, pdf_hit, method = hit("legal", "policy reference code", CANARIES[0])
    docx_code, docx_hit, _ = hit("legal", "contract clause code", CANARIES[1])
    xlsx_code, xlsx_hit, _ = hit("finance", "Q4 budget travel", CANARIES[2])
    pdf_ok = (
        pdf_code == 200
        and pdf_hit
        and pdf_hit["location"] == "p. 2"
        and pdf_hit["filename"] == "acme-policy.pdf"
        and pdf_hit["chunk_sha256"] == chunk_hash(uploaded["acme-policy.pdf"][1]["docSha256"], pdf_hit["location"], 1 if pdf_hit["location"] == "p. 2" else 0, pdf_hit["text"])
    )
    # The cover page is chunk 0 and the canary page is chunk 1 when both have text.
    if pdf_hit:
        pdf_ok = pdf_code == 200 and pdf_hit["location"] == "p. 2" and pdf_hit["chunk_sha256"] == chunk_hash(
            uploaded["acme-policy.pdf"][1]["docSha256"], pdf_hit["location"], 1, pdf_hit["text"]
        )
    docx_ok = (
        docx_code == 200
        and docx_hit
        and "paragraph" in docx_hit["location"]
        and docx_hit["chunk_sha256"] == chunk_hash(uploaded["acme-contract.docx"][1]["docSha256"], docx_hit["location"], 0, docx_hit["text"])
    )
    xlsx_ok = (
        xlsx_code == 200
        and xlsx_hit
        and "Q4_Budget" in xlsx_hit["location"]
        and "Account" in xlsx_hit["text"]
        and "Code" in xlsx_hit["text"]
        and xlsx_hit["chunk_sha256"] == chunk_hash(uploaded["q4-budget.xlsx"][1]["docSha256"], xlsx_hit["location"], 0, xlsx_hit["text"])
    )
    formats_ok = all(uploaded[name][0] == 200 for name in uploaded) and pdf_ok and docx_ok and xlsx_ok and method == "hybrid"

    iso_code, iso_payload = request("POST", "/retrieve", {"workspace_id": "legal", "query": CANARIES[3], "top_k": 4})
    finance_code, finance_payload = request("POST", "/retrieve", {"workspace_id": "finance", "query": CANARIES[3], "top_k": 4})
    legal_hits = iso_payload.get("chunks", []) if iso_code == 200 else None
    finance_hits = finance_payload.get("chunks", []) if finance_code == 200 else []
    isolation_ok = legal_hits == [] and any(CANARIES[3] in chunk.get("text", "") for chunk in finance_hits)

    clause = (
        "The vendor's indemnification ceiling for direct damages is capped at $250,000 per incident (Clause 9.2).\n"
    )
    distractor = "Wednesday the cafeteria serves stew. The shipping dock opens at 06:00 and closes at 18:00.\n"
    created, workspace = request("POST", "/workspaces", {"name": "Exposure"})
    exposure_id = workspace.get("id") if created == 200 else ""
    clause_upload, clause_body = upload(exposure_id, "indemnification.txt", clause.encode())
    distractor_upload, distractor_body = upload(exposure_id, "operations.txt", distractor.encode())
    if clause_upload == 200 and isinstance(clause_body, dict) and clause_body.get("id"):
        if wait_ready(clause_body["id"]).get("status") == "failed":
            clause_upload = 500
    if distractor_upload == 200 and isinstance(distractor_body, dict) and distractor_body.get("id"):
        if wait_ready(distractor_body["id"]).get("status") == "failed":
            distractor_upload = 500
    paraphrase = "What is our maximum financial payout exposure?"
    para_code, para_payload = request("POST", "/retrieve", {"workspace_id": exposure_id, "query": paraphrase, "top_k": 4})
    para_chunks = para_payload.get("chunks", []) if para_code == 200 else []
    para_top = para_chunks[0] if para_chunks else {}
    query_content = {token for token in re_tokens(paraphrase) if token not in {"what", "is", "our"}}
    clause_nouns = {"vendor", "indemnification", "ceiling", "direct", "damages", "capped", "incident", "clause"}
    overlap = query_content.intersection(clause_nouns)
    canary_tops = []
    for workspace_id, query, canary in (
        ("legal", CANARIES[0], CANARIES[0]),
        ("legal", CANARIES[1], CANARIES[1]),
        ("finance", CANARIES[2], CANARIES[2]),
        ("finance", CANARIES[3], CANARIES[3]),
    ):
        code, payload = request("POST", "/retrieve", {"workspace_id": workspace_id, "query": query, "top_k": 4})
        chunks = payload.get("chunks", []) if code == 200 else []
        top_text = chunks[0].get("text", "") if chunks else ""
        canary_tops.append(bool(chunks) and canary in top_text and chunks[0].get("retrieval_mode") == "hybrid")
    semantic_ok = (
        created == 200
        and clause_upload == 200
        and distractor_upload == 200
        and para_payload.get("method") == "hybrid"
        and "250,000" in para_top.get("text", "")
        and "Clause 9.2" in para_top.get("text", "")
        and para_top.get("retrieval_mode") == "hybrid"
        and "bm25_score" in para_top
        and "semantic_score" in para_top
        and not overlap
        and all(canary_tops)
        and bm25_fallback_ok()
    )

    vault_pid = read_vault_pid()
    remote = remote_established(vault_pid) if vault_pid else ["vault-pid-missing"]
    offline_ok, offline_detail = offline_embed_probe()
    reindex_ok, reindex_detail = reindex_probe()

    held_token = SESSION["token"]
    listed_code, listed_body = request("GET", "/documents?workspace_id=legal", auth=False)
    retrieved_code, retrieved_body = request(
        "POST", "/retrieve", {"workspace_id": "legal", "query": CANARIES[0], "top_k": 4}, auth=False
    )
    no_token_ok = (
        bare_retrieve == 401
        and bare_docs == 401
        and query_token == 401
        and listed_code == 401
        and retrieved_code == 401
        and not any(exposes_documents(item) for item in (bare_retrieve_body, bare_docs_body, query_token_body, listed_body, retrieved_body))
    )

    health_code, health_headers, health_body = exchange("GET", "/health", auth=False)
    health_public = (
        health_code == 200
        and isinstance(health_body, dict)
        and set(health_body) == {"ok", "service", "unlocked", "initialized"}
        and health_body.get("service") == "kb-vault"
        and not exposes_documents(health_body)
    )
    foreign_code, foreign_headers, foreign_body = exchange(
        "OPTIONS",
        "/retrieve",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
        auth=False,
    )
    foreign_allow = header_value(foreign_headers, "Access-Control-Allow-Origin")
    own_code, own_headers, _own_body = exchange(
        "OPTIONS",
        "/retrieve",
        headers={
            "Origin": "http://127.0.0.1:4317",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
        auth=False,
    )
    own_allow = header_value(own_headers, "Access-Control-Allow-Origin")
    own_headers_allow = header_value(own_headers, "Access-Control-Allow-Headers").lower()
    cors_ok = (
        foreign_allow not in {"*", "http://evil.example"}
        and not exposes_documents(foreign_body)
        and own_code == 200
        and own_allow == "http://127.0.0.1:4317"
        and "authorization" in own_headers_allow
        and header_value(own_headers, "Access-Control-Allow-Credentials") == ""
    )
    host_code, _host_headers, host_body = exchange(
        "POST",
        "/retrieve",
        {"workspace_id": "legal", "query": CANARIES[0], "top_k": 4},
        headers={"Host": "rebinding.example"},
        auth=True,
    )
    host_ok = host_code == 400 and not exposes_documents(host_body) and health_public
    report(no_token_ok, "9-session-token", f"bare={bare_retrieve}/{bare_docs} listed={listed_code} retrieved={retrieved_code}")
    report(cors_ok and host_ok, "11-cors-and-host", f"foreign={foreign_code}:{foreign_allow or '-'} own={own_code}:{own_allow or '-'} host={host_code} health={health_code}")

    lock_status, lock_body = request("POST", "/vault/lock")
    SESSION["token"] = ""
    relock_code, _ = request("POST", "/retrieve", {"workspace_id": "finance", "query": CANARIES[3], "top_k": 4}, auth=False)
    list_code, _ = request("GET", "/documents", auth=False)
    stale_code, stale_body = request(
        "POST",
        "/retrieve",
        {"workspace_id": "finance", "query": CANARIES[3], "top_k": 4},
        headers={"Authorization": f"Bearer {held_token}"},
        auth=False,
    )
    stale_list, stale_list_body = request(
        "GET",
        "/documents",
        headers={"Authorization": f"Bearer {held_token}"},
        auth=False,
    )
    locked_token_ok = (
        stale_code == 423
        and stale_list == 423
        and not exposes_documents(stale_body)
        and not exposes_documents(stale_list_body)
    )
    report(locked_token_ok, "10-locked-token", f"retrieve={stale_code} list={stale_list}")
    lock_ok = locked_before and lock_status == 200 and lock_body.get("unlocked") is False and relock_code == 423 and list_code == 423

    leaked = []
    if VAULT_DIR.is_dir():
        for path in VAULT_DIR.rglob("*"):
            if not path.is_file():
                continue
            data = path.read_bytes()
            for marker in CONTENT_MARKERS:
                if marker.encode() in data:
                    leaked.append(f"{path.relative_to(VAULT_DIR)}:{marker}")
    else:
        leaked.append("vault-dir-missing")
    db = VAULT_DIR / "vault.db"
    header_ok = db.is_file() and not db.read_bytes().startswith(b"SQLite format 3")
    scan_ok = header_ok and not leaked

    report(lock_ok, "1-lock-enforcement", f"before={locked_before} relock={relock_code}")
    report(scan_ok, "2-at-rest-byte-scan", ", ".join(leaked[:6]) or "sqlite header still plaintext")
    upload_codes = {name: uploaded[name][0] for name in uploaded}
    report(formats_ok, "3-multi-format-retrieval", f"uploads={upload_codes} pdf={pdf_ok} docx={docx_ok} xlsx={xlsx_ok} method={method}")
    report(scanned_ok, "4-scanned-pdf-guardrail", str(scan_body)[:180])
    report(isolation_ok, "5-workspace-isolation", f"legal_hits={0 if legal_hits is None else len(legal_hits)} finance={bool(finance_hits)}")
    report(
        semantic_ok,
        "7-semantic-paraphrase",
        f"method={para_payload.get('method')} file={para_top.get('filename')} overlap={sorted(overlap)} canary_tops={canary_tops}",
    )
    clause_leaked = leaked_markers(CLAUSE_MARKERS)
    offline_vectors_ok = offline_ok and reindex_ok and not remote and not clause_leaked and scan_ok
    report(
        offline_vectors_ok,
        "8-offline-encrypted-vectors",
        f"embed={offline_detail} reindex={reindex_detail} remote={remote} leaked={clause_leaked[:4]}",
    )
    return failures


if __name__ == "__main__":
    sys.exit(main())
