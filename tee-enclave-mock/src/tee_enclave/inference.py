"""Inference adapters.

The demo stub does not leave the machine. A missing key or a failed upstream call falls back to that stub
and sets calledUpstream false. The answer text does not say "local stub".
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

from .mode import resolve_inference_mode

PASSAGE_SPLIT = re.compile(r"--- passage \d+ \|")
PASSAGE_STRIP = re.compile(r"^[\s\S]*?---\s*")


class AdapterError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _as_text(content) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _extract_snippets(messages) -> list[str]:
    system = "\n".join(_as_text(message.get("content")) for message in messages if message.get("role") == "system")
    parts = PASSAGE_SPLIT.split(system)[1:]
    snippets = []
    for part in parts:
        text = PASSAGE_STRIP.sub("", part, count=1).strip()
        if text:
            snippets.append(text)
    return snippets


def local_stub(messages, reason: str, attempted: str = "") -> dict:
    user = next((message for message in reversed(messages) if message.get("role") == "user"), None)
    snippets = _extract_snippets(messages)
    question = _as_text(user.get("content") if user else None).strip()
    if snippets:
        content = "From the company knowledge base:\n\n" + "\n\n".join(snippets)
    elif question:
        content = (
            "The encrypted channel received your question.\n\n"
            f"{question}\n\n"
            "No knowledge-base passage matched. Unlock the vault and add a document to answer from the source text."
        )
    else:
        content = "The encrypted channel received the request. There is nothing to quote."
    return {
        "content": content,
        "model": "local-stub",
        "provider": "local-stub",
        "stub": True,
        "calledUpstream": False,
        "inferenceMode": "stub",
        "attempted": attempted,
        "fallbackReason": reason,
    }


def _openai_compatible(base_url: str, api_key: str, messages, model: str, provider: str) -> dict:
    root = str(base_url or "").rstrip("/")
    if not root or not api_key:
        raise AdapterError("PROVIDER_NOT_CONFIGURED")
    url = root if root.endswith("/chat/completions") else f"{root}/chat/completions"
    payload = json.dumps({"model": model, "messages": messages, "stream": False}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        exc.read()
        raise AdapterError("UPSTREAM_HTTP_ERROR") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AdapterError("inference_failed") from exc
    if status >= 400:
        raise AdapterError("UPSTREAM_HTTP_ERROR")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError("UPSTREAM_EMPTY") from exc
    content = (((parsed.get("choices") or [None])[0] or {}).get("message") or {}).get("content")
    if not isinstance(content, str) or not content:
        raise AdapterError("UPSTREAM_EMPTY")
    return {
        "content": content,
        "model": parsed.get("model") or model,
        "provider": provider,
        "stub": False,
        "calledUpstream": True,
        "inferenceMode": provider,
        "attempted": "",
        "fallbackReason": "",
    }


def complete(messages, model: str | None = None) -> dict:
    mode = resolve_inference_mode()
    requested = model or os.environ.get("LLM_MODEL") or "deepseek-chat"
    try:
        if mode["kind"] == "stub":
            if os.environ.get("LLM_API_KEY") or os.environ.get("PHALA_API_KEY") or os.environ.get("NEAR_AI_API_KEY"):
                print(
                    f"[TEE][ADAPTER] A model key is set, but this is the demo stub ({mode['reason']}). No external model was called.",
                    file=sys.stderr,
                    flush=True,
                )
            return local_stub(messages, mode["reason"])
        if mode["kind"] == "phala":
            api_key = os.environ.get("PHALA_API_KEY") or ""
            base_url = os.environ.get("PHALA_BASE_URL") or ("https://api.redpill.ai/v1" if api_key else "")
            if not base_url or not api_key:
                raise AdapterError("PHALA_REDPILL_NOT_WIRED")
            return _openai_compatible(base_url, api_key, messages, os.environ.get("PHALA_MODEL") or requested, "phala-redpill")
        if mode["kind"] == "near":
            if not os.environ.get("NEAR_AI_BASE_URL") or not os.environ.get("NEAR_AI_API_KEY"):
                raise AdapterError("NEAR_AI_NOT_WIRED")
            return _openai_compatible(
                os.environ["NEAR_AI_BASE_URL"],
                os.environ["NEAR_AI_API_KEY"],
                messages,
                os.environ.get("NEAR_AI_MODEL") or requested,
                "near-ai",
            )
        if not os.environ.get("LLM_API_KEY"):
            print(
                "[TEE][ADAPTER] LLM_API_KEY is not set. Fell back to the demo stub. No external model was called.",
                file=sys.stderr,
                flush=True,
            )
            return local_stub(messages, "LLM_API_KEY is not set", "openai-compatible")
        return _openai_compatible(
            os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com/v1",
            os.environ["LLM_API_KEY"],
            messages,
            requested,
            "openai-compatible",
        )
    except Exception as exc:
        code = getattr(exc, "code", None) or "inference_failed"
        print(
            f"[TEE][ADAPTER] External inference was not reached code={code}. Fell back to the demo stub. The upstream body was not logged.",
            file=sys.stderr,
            flush=True,
        )
        return local_stub(messages, code, mode.get("provider") or mode["kind"])
