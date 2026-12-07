"""Process counters for the blind router. No tenant id, no body, no key."""

from __future__ import annotations

import threading

REASONS = (
    "rate_limited",
    "plaintext_rejected",
    "bad_json",
    "payload_too_large",
    "upstream_error",
)

_lock = threading.Lock()
_requests = 0
_rejected = {reason: 0 for reason in REASONS}
_ciphertext_bytes = 0


def reset() -> None:
    global _requests, _ciphertext_bytes
    with _lock:
        _requests = 0
        _ciphertext_bytes = 0
        for reason in REASONS:
            _rejected[reason] = 0


def note_request() -> None:
    global _requests
    with _lock:
        _requests += 1


def note_reject(reason: str) -> None:
    if reason not in _rejected:
        raise ValueError(reason)
    with _lock:
        _rejected[reason] += 1


def note_forward(ciphertext_bytes: int) -> None:
    global _ciphertext_bytes
    if ciphertext_bytes < 0:
        return
    with _lock:
        _ciphertext_bytes += ciphertext_bytes


def render() -> str:
    with _lock:
        requests = _requests
        rejected = dict(_rejected)
        forwarded = _ciphertext_bytes
    lines = [
        "# HELP router_requests_total Chat completion requests received.",
        "# TYPE router_requests_total counter",
        f"router_requests_total {requests}",
        "# HELP router_rejected_total Chat completion requests rejected by reason.",
        "# TYPE router_rejected_total counter",
    ]
    for reason in REASONS:
        lines.append(f'router_rejected_total{{reason="{reason}"}} {rejected[reason]}')
    lines.extend(
        [
            "# HELP router_ciphertext_bytes_forwarded Ciphertext bytes sent upstream.",
            "# TYPE router_ciphertext_bytes_forwarded counter",
            f"router_ciphertext_bytes_forwarded {forwarded}",
        ]
    )
    return "\n".join(lines) + "\n"
