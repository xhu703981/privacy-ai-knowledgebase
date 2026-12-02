"""Browser half of the live Chutes check.

The shell wrapper starts 8641 with the key and then runs this file.
This file does not read the API key.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

WEB = os.environ.get("WEB_URL") or "http://127.0.0.1:4317"
CANARY = os.environ.get("CHUTES_LIVE_CANARY") or "CANARY-LIVE-8841"
PASSPHRASE = os.environ.get("VAULT_PASSPHRASE") or "vault-demo-passphrase"
FAILED = 0


def report(ok: bool, name: str, detail: str = "") -> None:
    global FAILED
    line = f"{'PASS' if ok else 'FAIL'} {name}{(' ' + detail) if detail else ''}"
    if ok:
        print(line)
    else:
        FAILED += 1
        print(line, file=sys.stderr)


def main() -> int:
    global FAILED
    with JsHost() as host:
        page = host.new_page(1440, 960)
        network_bodies: list[str] = []

        def on_request(request):
            if request.method == "POST" and "/v1/chat/completions" in request.url:
                network_bodies.append(request.post_data or "")

        page.on("request", on_request)
        try:
            page.goto(WEB, wait_until="domcontentloaded")
            page.wait_for_function(
                """() => {
                  const state = document.querySelector('[data-testid="security-badge"]')?.getAttribute('data-state');
                  return state === 'verified' || state === 'failed';
                }""",
                timeout=180000,
            )
            badge = page.get_by_test_id("security-badge")
            state = badge.get_attribute("data-state")
            channel = badge.get_attribute("data-channel")
            badge_text = " ".join(badge.inner_text().split())
            attested = state == "verified" and channel == "chutes" and "Hardware E2EE Verified" in badge_text
            report(attested, "attestation-badge", f"state={state} channel={channel} text={badge_text}")
            badge.click()
            page.get_by_test_id("auditor-drawer").wait_for(timeout=10000)
            detail = page.get_by_test_id("hardware-detail").inner_text()
            claim = page.get_by_test_id("attestation-claim").inner_text()
            drawer = f"{claim}\n{detail}"
            report(attested and "Intel TDX DCAP: ran, status UpToDate" in drawer, "dcap-uptodate")
            report(attested and "TD debug: disabled" in drawer and "not disabled" not in drawer, "debug-disabled")
            report(attested and "the browser recomputed the same value" in drawer, "report-data-binding")
            report(attested and "NVIDIA GPU: ran and passed" in drawer, "gpu-attestation")
            report(attested and "Key-possession signature: checked" in drawer, "rsa-possession")
            report(attested and "Intel DCAP status is UpToDate and the NVIDIA GPU attestation passed." in drawer, "attestation-claim")
            if not attested:
                report(False, "e2ee-canary", "not sent because attestation did not pass")
                report(False, "ciphertext-request", "not sent")
            else:
                note = Path(tempfile.gettempdir()) / "chutes-live-note.txt"
                note.write_text(f"The live reference code is {CANARY}.\n", encoding="utf-8")
                page.get_by_test_id("vault-status").click()
                page.get_by_test_id("vault-modal").wait_for()
                if page.get_by_test_id("vault-init").count():
                    page.get_by_test_id("vault-passphrase").fill(PASSPHRASE)
                    page.get_by_test_id("vault-init").click()
                    page.get_by_test_id("vault-unlock").wait_for(timeout=20000)
                if page.get_by_test_id("vault-unlock").count():
                    page.get_by_test_id("vault-passphrase").fill(PASSPHRASE)
                    page.get_by_test_id("vault-unlock").click()
                page.get_by_test_id("vault-lock").wait_for(timeout=20000)
                page.get_by_role("button", name="Close vault").click()
                page.get_by_test_id("workspace-select").select_option("general")
                page.get_by_test_id("vault-status").click()
                page.get_by_test_id("vault-upload").set_input_files(str(note))
                page.locator('[data-testid="vault-doc"]').first.wait_for(timeout=20000)
                page.get_by_role("button", name="Close vault").click()
                page.get_by_test_id("chat-input").fill("Which live reference code is recorded?")
                page.get_by_test_id("send-button").click()
                page.get_by_test_id("assistant-text").wait_for(timeout=180000)
                answer = page.get_by_test_id("assistant-text").inner_text()
                body = network_bodies[0] if network_bodies else ""
                posted = False
                try:
                    payload = json.loads(body)
                    posted = (
                        len(network_bodies) == 1
                        and payload.get("stream") is False
                        and payload.get("provider") == "chutes"
                        and isinstance(payload.get("ciphertext"), str)
                        and CANARY not in body
                        and "live reference code" not in body
                    )
                except json.JSONDecodeError:
                    posted = False
                report(posted, "ciphertext-request", f"posts={len(network_bodies)}")
                report(CANARY in answer, "e2ee-canary", "" if CANARY in answer else f"answer={' '.join(answer[:180].split())}")
                note.unlink()
        except Exception as error:
            message = str(error)[:300] if str(error) else "browser check failed"
            report(False, "live-ui", message)
        finally:
            page.close()
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
