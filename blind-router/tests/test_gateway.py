"""Token bucket and /metrics for the blind router. No key material is printed."""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blind-router" / "src"))

from blind_router import limiter, metrics  # noqa: E402
from blind_router import main as router_main  # noqa: E402
from blind_router.main import BODY_LIMIT, app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

API = {"Authorization": "Bearer sk-demo-blind-router"}


def _headers(tenant: str | None = None) -> dict[str, str]:
    headers = dict(API)
    if tenant is not None:
        headers["X-Tenant-Id"] = tenant
    return headers


def _cipher(count: int = 44) -> dict:
    return {
        "stream": False,
        "model": "demo",
        "ephemeralPublicKey": "abc",
        "nonce": "def",
        "messages": "A" * count,
    }


def _metric(text: str, name: str, reason: str | None = None) -> int:
    if reason is None:
        prefix = name + " "
    else:
        prefix = f'{name}{{reason="{reason}"}} '
    for line in text.splitlines():
        if line.startswith(prefix):
            return int(line.rsplit(" ", 1)[1])
    raise AssertionError(prefix)


class _Client:
    calls = 0
    mode = "refuse"

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, *args, **kwargs):
        type(self).calls += 1
        if type(self).mode == "ok":
            return _Upstream()
        raise httpx.ConnectError("stopped")


class _Upstream:
    status_code = 200
    content = b"{}"
    headers = {"content-type": "application/json"}
    is_success = True


class LimiterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name) for name in ("ROUTER_BURST", "ROUTER_RATE_PER_SEC")}
        os.environ["ROUTER_BURST"] = "2"
        os.environ["ROUTER_RATE_PER_SEC"] = "10"
        limiter.reset()
        metrics.reset()
        limiter.clock = time.monotonic
        _Client.calls = 0
        _Client.mode = "refuse"
        self._original = router_main.httpx.AsyncClient
        router_main.httpx.AsyncClient = _Client
        self.client = TestClient(app)

    def tearDown(self) -> None:
        router_main.httpx.AsyncClient = self._original
        limiter.clock = time.monotonic
        limiter.reset()
        metrics.reset()
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_burst_then_429_does_not_forward(self) -> None:
        os.environ["ROUTER_BURST"] = "2"
        limiter.reset()
        first = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        second = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        third = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        self.assertEqual(first.status_code, 502)
        self.assertEqual(second.status_code, 502)
        self.assertEqual(third.status_code, 429)
        self.assertEqual(third.json()["error"], "rate_limited")
        self.assertGreaterEqual(int(third.headers["retry-after"]), 1)
        self.assertEqual(_Client.calls, 2)

    def test_refill_after_time(self) -> None:
        os.environ["ROUTER_BURST"] = "1"
        os.environ["ROUTER_RATE_PER_SEC"] = "5"
        now = {"t": 1000.0}
        limiter.clock = lambda: now["t"]
        limiter.reset()
        opened = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        blocked = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        self.assertEqual(opened.status_code, 502)
        self.assertEqual(blocked.status_code, 429)
        now["t"] = 1000.2
        again = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        self.assertEqual(again.status_code, 502)
        self.assertEqual(_Client.calls, 2)

    def test_tenants_are_isolated(self) -> None:
        os.environ["ROUTER_BURST"] = "1"
        now = {"t": 50.0}
        limiter.clock = lambda: now["t"]
        limiter.reset()
        alpha = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        alpha_again = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher())
        beta = self.client.post("/v1/chat/completions", headers=_headers("beta"), json=_cipher())
        by_ip = self.client.post("/v1/chat/completions", headers=_headers(), json=_cipher())
        self.assertEqual(alpha.status_code, 502)
        self.assertEqual(alpha_again.status_code, 429)
        self.assertEqual(beta.status_code, 502)
        self.assertEqual(by_ip.status_code, 502)
        shared = self.client.post(
            "/v1/chat/completions",
            headers=_headers("not a key"),
            json=_cipher(),
        )
        self.assertEqual(shared.status_code, 429)

    def test_metrics_count_each_reject_and_forwarded_bytes(self) -> None:
        os.environ["ROUTER_BURST"] = "30"
        limiter.reset()
        metrics.reset()
        plain = self.client.post(
            "/v1/chat/completions",
            headers=_headers("alpha"),
            json={"stream": False, "messages": [{"role": "user", "content": "hello"}]},
        )
        bad = self.client.post(
            "/v1/chat/completions",
            headers={**_headers("alpha"), "Content-Type": "application/json"},
            content=b"{",
        )
        huge = self.client.post(
            "/v1/chat/completions",
            headers=_headers("alpha"),
            content=b"x" * (BODY_LIMIT + 1),
        )
        limited_env = os.environ["ROUTER_BURST"]
        os.environ["ROUTER_BURST"] = "1"
        limiter.reset()
        self.client.post("/v1/chat/completions", headers=_headers("meter"), json=_cipher(44))
        blocked = self.client.post("/v1/chat/completions", headers=_headers("meter"), json=_cipher(44))
        os.environ["ROUTER_BURST"] = limited_env
        _Client.mode = "ok"
        _Client.calls = 0
        limiter.reset()
        forwarded = self.client.post("/v1/chat/completions", headers=_headers("alpha"), json=_cipher(44))
        self.assertEqual(plain.status_code, 400)
        self.assertEqual(plain.json()["error"], "plaintext_rejected")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["error"], "bad_json")
        self.assertEqual(huge.status_code, 413)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(forwarded.status_code, 200)
        body = self.client.get("/metrics").text
        self.assertEqual(_metric(body, "router_requests_total"), 6)
        self.assertEqual(_metric(body, "router_rejected_total", "plaintext_rejected"), 1)
        self.assertEqual(_metric(body, "router_rejected_total", "bad_json"), 1)
        self.assertEqual(_metric(body, "router_rejected_total", "payload_too_large"), 1)
        self.assertEqual(_metric(body, "router_rejected_total", "rate_limited"), 1)
        self.assertEqual(_metric(body, "router_rejected_total", "upstream_error"), 1)
        self.assertEqual(_metric(body, "router_ciphertext_bytes_forwarded"), 44)
        self.assertNotIn("alpha", body)
        self.assertNotIn("meter", body)
        self.assertNotIn("sk-demo", body)
        self.assertIn("text/plain", self.client.get("/metrics").headers["content-type"])


if __name__ == "__main__":
    unittest.main()
