"""Call the Chutes chat API from the user's own process.

Chutes' OpenAI-compatible endpoint is https://llm.chutes.ai/v1/chat/completions.
TLS is their transport. This module does not add a second seal, and it never
receives the vault passphrase or the database key.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE = "https://llm.chutes.ai"
DEFAULT_MODEL = "google/gemma-4-31B-turbo-TEE"


class ChutesError(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code = code
        self.status = status


def chutes_base() -> str:
    return (os.environ.get("CHUTES_BASE_URL") or DEFAULT_BASE).rstrip("/")


def chutes_model() -> str:
    return (os.environ.get("CHUTES_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def urlopen(request: urllib.request.Request, timeout: float = 120):
    return urllib.request.urlopen(request, timeout=timeout)


def complete_chat(api_key: str, messages: list[dict], model: str | None = None, base_url: str | None = None) -> str:
    key = (api_key or "").strip()
    if not key:
        raise ChutesError("chutes-key-missing", 400)
    root = (base_url or chutes_base()).rstrip("/")
    chosen = (model or chutes_model()).strip()
    payload = json.dumps({"model": chosen, "messages": messages, "stream": False}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{root}/v1/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        exc.read()
        raise ChutesError("chutes-failed", 502) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ChutesError("chutes-unreachable", 502) from exc
    try:
        body = json.loads(raw.decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ChutesError("chutes-failed", 502) from exc
    if not isinstance(content, str) or not content.strip():
        raise ChutesError("chutes-failed", 502)
    return content
