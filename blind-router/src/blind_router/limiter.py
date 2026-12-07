"""In-memory token bucket for the blind router.

The bucket key is the X-Tenant-Id header when the value is 1 to 64 characters
from the set A-Z, a-z, 0-9, dot, underscore, colon, and hyphen. Otherwise the
key is the client IP. The table holds at most 4096 keys. A new key past that
limit shares the overflow bucket. Buckets live in this process only.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from dataclasses import dataclass

HEADER_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
DEFAULT_RATE = 10.0
DEFAULT_BURST = 30
MAX_BUCKETS = 4096

_lock = threading.Lock()
_buckets: dict[str, tuple[float, float]] = {}
clock = time.monotonic


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return value


def rate_per_sec() -> float:
    return _positive_float("ROUTER_RATE_PER_SEC", DEFAULT_RATE)


def burst() -> int:
    return _positive_int("ROUTER_BURST", DEFAULT_BURST)


def bucket_key(header: str | None, host: str | None) -> str:
    value = (header or "").strip()
    if HEADER_KEY.fullmatch(value):
        return "header:" + value
    address = (host or "").strip() or "unknown"
    return "ip:" + address


def reset() -> None:
    with _lock:
        _buckets.clear()


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int


def take(key: str, now: float | None = None) -> Decision:
    """Spend one token. retry_after is whole seconds, at least 1, when denied."""
    moment = clock() if now is None else now
    capacity = float(burst())
    refill = rate_per_sec()
    with _lock:
        stored = key if key in _buckets or len(_buckets) < MAX_BUCKETS else "overflow"
        tokens, updated = _buckets.get(stored, (capacity, moment))
        elapsed = max(0.0, moment - updated)
        tokens = min(capacity, tokens + elapsed * refill)
        if tokens >= 1.0:
            _buckets[stored] = (tokens - 1.0, moment)
            return Decision(True, 0)
        _buckets[stored] = (tokens, moment)
        missing = 1.0 - tokens
        wait = 1 if refill <= 0 else max(1, math.ceil(missing / refill))
        return Decision(False, wait)
