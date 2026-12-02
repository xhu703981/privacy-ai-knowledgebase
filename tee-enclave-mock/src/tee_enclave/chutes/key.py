"""The Chutes API key stays on port 8641. Never print it."""

from __future__ import annotations

import os
from pathlib import Path


def load_chutes_key() -> str:
    from_env = str(os.environ.get("CHUTES_API_KEY") or "").strip()
    if from_env:
        return from_env.split()[0]
    directory = str(os.environ.get("CHUTES_KEY_DIR") or "").strip()
    if not directory:
        return ""
    try:
        text = (Path(directory) / "api-key").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def chutes_key_configured() -> bool:
    return bool(load_chutes_key())
