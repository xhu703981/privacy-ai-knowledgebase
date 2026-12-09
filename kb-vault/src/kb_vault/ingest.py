"""Local parsers. Nothing here calls a network or an embedding API."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass

import fitz
from docx import Document
from openpyxl import load_workbook

TARGET = 900
OVERLAP = 120
# Bump this when the chunk boundaries change. The worker then rebuilds from the stored original.
CHUNKER_VERSION = "text-v1"


class ScannedPdfUnsupported(Exception):
    """The PDF has no extractable text."""


@dataclass
class ParsedChunk:
    chunk_index: int
    location: str
    text: str
    chunk_sha256: str


def doc_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def chunk_sha256(document_sha: str, location: str, chunk_index: int, text: str) -> str:
    material = f"{document_sha}:{location}:{chunk_index}:{text}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _pack(parts: list[tuple[str, str]], document_sha: str) -> list[ParsedChunk]:
    """parts are (location, text) already sized. Indexes are assigned here."""
    chunks: list[ParsedChunk] = []
    for location, text in parts:
        cleaned = text.strip()
        if not cleaned:
            continue
        index = len(chunks)
        chunks.append(
            ParsedChunk(
                chunk_index=index,
                location=location,
                text=cleaned,
                chunk_sha256=chunk_sha256(document_sha, location, index, cleaned),
            )
        )
    return chunks


def _split_long(text: str, location: str) -> list[tuple[str, str]]:
    text = text.strip()
    if len(text) <= TARGET:
        return [(location, text)] if text else []
    pieces: list[tuple[str, str]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + TARGET)
        pieces.append((location, text[start:end].strip()))
        if end == len(text):
            break
        start = max(0, end - OVERLAP)
    return [(loc, piece) for loc, piece in pieces if piece]


def parse_pdf(raw: bytes, document_sha: str) -> list[ParsedChunk]:
    document = fitz.open(stream=raw, filetype="pdf")
    try:
        pages = [(index, (page.get_text("text") or "").strip()) for index, page in enumerate(document, start=1)]
    finally:
        document.close()
    if sum(len(text) for _, text in pages) == 0:
        raise ScannedPdfUnsupported()
    parts: list[tuple[str, str]] = []
    for number, text in pages:
        parts.extend(_split_long(text, f"p. {number}"))
    return _pack(parts, document_sha)


def parse_docx(raw: bytes, document_sha: str) -> list[ParsedChunk]:
    document = Document(io.BytesIO(raw))
    paragraphs = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    parts: list[tuple[str, str]] = []
    buffer: list[str] = []
    start_index = 1

    def flush() -> None:
        nonlocal buffer, start_index
        if not buffer:
            return
        end_index = start_index + len(buffer) - 1
        location = f"paragraphs {start_index}-{end_index}"
        parts.extend(_split_long("\n\n".join(buffer), location))
        start_index = end_index + 1
        buffer = []

    for paragraph in paragraphs:
        buffer.append(paragraph)
        if sum(len(item) for item in buffer) >= TARGET:
            flush()
    flush()
    for table_index, table in enumerate(document.tables, start=1):
        rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
        text = "\n".join(row for row in rows if row.strip())
        parts.extend(_split_long(text, f"table {table_index}"))
    if not parts:
        raise ValueError("empty-docx")
    return _pack(parts, document_sha)


def _sheet_chunks(name: str, rows: list[list[str]]) -> list[tuple[str, str]]:
    rows = [[cell.strip() for cell in row] for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return []
    header = rows[0]
    header_line = " | ".join(header)
    body = rows[1:]
    if not body:
        return [(f"Sheet: {name} (rows 1-1)", header_line)]
    pieces: list[tuple[str, str]] = []
    step = 20
    for offset in range(0, len(body), step):
        part = body[offset : offset + step]
        first = offset + 2
        last = first + len(part) - 1
        lines = [header_line, *[" | ".join(row) for row in part]]
        if offset == 0:
            location = f"Sheet: {name} (rows 1-{last})"
        else:
            location = f"Sheet: {name} (rows 1, {first}-{last})"
        pieces.append((location, "\n".join(lines)))
    return pieces


def parse_xlsx(raw: bytes, document_sha: str) -> list[ParsedChunk]:
    workbook = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    try:
        parts: list[tuple[str, str]] = []
        for sheet in workbook.worksheets:
            rows = [["" if value is None else str(value) for value in row] for row in sheet.iter_rows(values_only=True)]
            parts.extend(_sheet_chunks(sheet.title, rows))
    finally:
        workbook.close()
    if not parts:
        raise ValueError("empty-xlsx")
    return _pack(parts, document_sha)


def parse_csv(raw: bytes, document_sha: str, sheet_name: str) -> list[ParsedChunk]:
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = [[cell.strip() for cell in row] for row in reader]
    parts = _sheet_chunks(sheet_name, rows)
    if not parts:
        raise ValueError("empty-csv")
    return _pack(parts, document_sha)


def parse_text(raw: bytes, document_sha: str) -> list[ParsedChunk]:
    text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    if not paragraphs:
        line = text.strip()
        paragraphs = [line] if line else []
    if not paragraphs:
        raise ValueError("empty-text")
    parts: list[tuple[str, str]] = []
    buffer: list[str] = []
    start_index = 1

    def flush() -> None:
        nonlocal buffer, start_index
        if not buffer:
            return
        end_index = start_index + len(buffer) - 1
        parts.extend(_split_long("\n\n".join(buffer), f"paragraphs {start_index}-{end_index}"))
        start_index = end_index + 1
        buffer = []

    for paragraph in paragraphs:
        buffer.append(paragraph)
        if sum(len(item) for item in buffer) >= TARGET:
            flush()
    flush()
    return _pack(parts, document_sha)


def parse_upload(filename: str, raw: bytes) -> tuple[str, list[ParsedChunk]]:
    document_sha = doc_sha256(raw)
    lower = filename.lower()
    if lower.endswith(".pdf"):
        return document_sha, parse_pdf(raw, document_sha)
    if lower.endswith(".docx"):
        return document_sha, parse_docx(raw, document_sha)
    if lower.endswith(".xlsx"):
        return document_sha, parse_xlsx(raw, document_sha)
    if lower.endswith(".csv"):
        stem = filename.rsplit(".", 1)[0]
        return document_sha, parse_csv(raw, document_sha, stem)
    if lower.endswith(".txt") or lower.endswith(".md"):
        return document_sha, parse_text(raw, document_sha)
    raise ValueError("unsupported-type")
