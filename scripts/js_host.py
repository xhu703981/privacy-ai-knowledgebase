"""Load shared/*.js inside system Chrome.

The browser imports the repository files unchanged. Python does not reimplement that cryptography.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]


def _reexec_dev_venv() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        venv = ROOT / ".venv" / "bin" / "python"
        if venv.is_file() and Path(sys.executable).resolve() != venv.resolve():
            os.execv(str(venv), [str(venv), *sys.argv])
        raise SystemExit("Install the dev tools with: python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt")


_reexec_dev_venv()
from playwright.sync_api import sync_playwright
SHARED = ROOT / "shared"
NOBLE = ROOT / "frontend" / "node_modules"

HARNESS = """<!doctype html>
<meta charset="utf-8">
<script type="importmap">
{
  "imports": {
    "@noble/hashes/": "/nm/@noble/hashes/",
    "@noble/ciphers/": "/nm/@noble/ciphers/esm/",
    "@noble/post-quantum/": "/nm/@noble/post-quantum/",
    "@noble/curves/": "/nm/@noble/curves/"
  }
}
</script>
<script type="module">
try {
  window.__mods = {
    protocol: await import("/shared/protocol.js"),
    bind: await import("/shared/chutes-bind.js"),
    e2ee: await import("/shared/chutes-e2ee.js"),
  };
  window.__ready = true;
} catch (error) {
  window.__bootError = String(error && error.stack || error);
  window.__ready = true;
}
</script>
"""


def _under(root: Path, relative: str) -> Path | None:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path in {"/", "/harness.html"}:
            body = HARNESS.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/shared/"):
            target = _under(SHARED, path[len("/shared/") :])
        elif path.startswith("/nm/"):
            target = _under(NOBLE, path[len("/nm/") :])
        else:
            target = None
        if target is None:
            self.send_error(404)
            return
        data = target.read_bytes()
        kind = "text/javascript; charset=utf-8" if target.suffix in {".js", ".mjs"} else "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class JsHost:
    """One Chrome page with the shared modules already imported."""

    def __init__(self) -> None:
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._play = None
        self.browser = None
        self.page = None

    def __enter__(self) -> "JsHost":
        self._thread.start()
        port = self._httpd.server_address[1]
        self._play = sync_playwright().start()
        self.browser = self._play.chromium.launch(channel="chrome", headless=True)
        self.page = self.browser.new_page()
        self.page.goto(f"http://127.0.0.1:{port}/harness.html", wait_until="domcontentloaded")
        self.page.wait_for_function("() => window.__ready === true", timeout=20000)
        error = self.page.evaluate("() => window.__bootError || ''")
        if error:
            raise RuntimeError(error)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.browser is not None:
            self.browser.close()
        if self._play is not None:
            self._play.stop()
        self._httpd.shutdown()

    def new_page(self, width: int, height: int):
        return self.browser.new_page(viewport={"width": width, "height": height})

    def call(self, source: str, arg=None):
        """Run an async function (mods, arg) => result inside the page."""
        return self.page.evaluate(
            """async ({source, arg}) => {
              const fn = new Function("mods", "arg", "return (async () => {\\n" + source + "\\n})()");
              return await fn(window.__mods, arg);
            }""",
            {"source": source, "arg": arg},
        )


def dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"))
