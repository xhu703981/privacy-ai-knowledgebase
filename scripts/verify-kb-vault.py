#!/usr/bin/env python3
"""Empirical checks for the local encrypted knowledge base.

Prints PASS or FAIL. A FAIL exits non-zero. This does not call a model API.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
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

failures = 0


def report(ok: bool, name: str, detail: str = "") -> None:
    global failures
    line = f"{'PASS' if ok else 'FAIL'} {name}"
    if detail and not ok:
        line = f"{line}: {detail}"
    print(line)
    if not ok:
        failures += 1


def request(method: str, path: str, payload: dict | None = None, raw: bytes | None = None, headers: dict | None = None):
    data = raw if raw is not None else (None if payload is None else json.dumps(payload).encode())
    req = urllib.request.Request(VAULT + path, data=data, method=method)
    if payload is not None and raw is None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            body = response.read()
            return response.status, json.loads(body.decode() or "null")
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"raw": text}
        return exc.code, parsed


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
    ok = proc.returncode != 0 and "LLM_API_KEY" in combined and sentinel not in combined
    report(ok, "startup-refuses-model-key", combined[-240:].replace("\n", " "))


def main() -> int:
    files = build_fixtures()
    refuse_model_key()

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

    unlock_status, unlock_body = request("POST", "/vault/unlock", {"passphrase": PASSPHRASE})
    if unlock_status != 200 or unlock_body.get("unlocked") is not True:
        report(False, "1-lock-enforcement", f"unlock failed: {unlock_status} {unlock_body}")
        return 1

    before_docs, before_body = request("GET", "/documents?workspace_id=legal")
    before_count = len(before_body.get("documents", [])) if before_docs == 200 else -1
    scan_status, scan_body = upload("legal", "scanned-empty.pdf", files["scanned-empty.pdf"])
    detail = scan_body.get("detail") if isinstance(scan_body, dict) else {}
    scanned_ok = (
        scan_status == 422
        and isinstance(detail, dict)
        and detail.get("error") == "scanned_pdf_unsupported"
        and "no extractable text" in detail.get("message", "").lower()
    )
    after_docs, after_body = request("GET", "/documents?workspace_id=legal")
    scanned_ok = scanned_ok and after_docs == 200 and len(after_body.get("documents", [])) == before_count

    uploaded = {}
    for filename, workspace in (
        ("acme-policy.pdf", "legal"),
        ("acme-contract.docx", "legal"),
        ("q4-budget.xlsx", "finance"),
        ("finance-note.txt", "finance"),
    ):
        code, stored = upload(workspace, filename, files[filename])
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
    formats_ok = all(uploaded[name][0] == 200 for name in uploaded) and pdf_ok and docx_ok and xlsx_ok and method == "bm25"

    iso_code, iso_payload = request("POST", "/retrieve", {"workspace_id": "legal", "query": CANARIES[3], "top_k": 4})
    finance_code, finance_payload = request("POST", "/retrieve", {"workspace_id": "finance", "query": CANARIES[3], "top_k": 4})
    legal_hits = iso_payload.get("chunks", []) if iso_code == 200 else None
    finance_hits = finance_payload.get("chunks", []) if finance_code == 200 else []
    isolation_ok = legal_hits == [] and any(CANARIES[3] in chunk.get("text", "") for chunk in finance_hits)

    lock_status, lock_body = request("POST", "/vault/lock")
    relock_code, _ = request("POST", "/retrieve", {"workspace_id": "finance", "query": CANARIES[3], "top_k": 4})
    list_code, _ = request("GET", "/documents")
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
    report(isolation_ok, "5-workspace-isolation", f"legal={legal_hits} finance={bool(finance_hits)}")
    print("e2e channel pending: the UI script checks the mock enclave because this machine has no Chutes API key")
    return failures


if __name__ == "__main__":
    sys.exit(main())
