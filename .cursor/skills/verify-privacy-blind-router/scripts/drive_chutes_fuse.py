"""Prove Chutes mode fails closed.

A shape-valid quote, a failed-instance id, and a helper that claims UpToDate
without a matching report_data must not light the green shield or send chat.

  python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_chutes_fuse.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
from js_host import JsHost  # noqa: E402

WEB = "http://127.0.0.1:4317"
EVIDENCE = ROOT / ".cursor/skills/verify-privacy-blind-router/evidence/chutes-fuse"
MOCK_FINGERPRINT = "8e003bd515aff085064062554ce7f431ea05a6c87604e258e9b80af3a10f1832"

FIXTURE = r"""
const { bytesToB64 } = mods.protocol;
const { expectedReportData } = mods.bind;
const { ml_kem768 } = await import("@noble/post-quantum/ml-kem.js");
const keys = ml_kem768.keygen();
const pubkey = bytesToB64(keys.publicKey);
const expected = await expectedReportData(String(arg.nonce || ""), pubkey);
function quoteFor(hex) {
  const quote = new Uint8Array(700);
  if (hex) {
    const raw = new Uint8Array(hex.match(/../g).map((part) => parseInt(part, 16)));
    quote.set(raw, 48 + 520);
  }
  let text = "";
  for (let i = 0; i < quote.length; i += 1) text += String.fromCharCode(quote[i]);
  return btoa(text);
}
return { pubkey, expected, matchingQuote: quoteFor(expected), emptyQuote: quoteFor("") };
"""


def fail(message: str) -> None:
    print(f"FAIL {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    mode = {"value": "shape"}
    counts = {"attestation": 0, "chat": 0}
    with JsHost() as host:
        page = host.new_page(1280, 800)

        def on_request(request):
            if request.method == "POST" and "/v1/chat/completions" in request.url:
                counts["chat"] += 1

        page.on("request", on_request)

        def attestation(route):
            counts["attestation"] += 1
            route.fulfill(status=409, content_type="application/json", body=json.dumps({"error": "chutes_channel"}))

        def channel(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "provider": "chutes",
                "channel": "chutes",
                "model": "google/gemma-4-31B-turbo-TEE",
                "chuteId": "",
                "keyConfigured": False,
                "stream": False,
            }))

        def verify(route):
            posted = json.loads(route.request.post_data or "{}")
            made = host.call(FIXTURE, {"nonce": posted.get("attestationNonce") or "", "mode": mode["value"]})
            matching = mode["value"] == "shape"
            body = {
                "provider": "chutes",
                "verified": False,
                "reason": "no-verified-instance",
                "model": "google/gemma-4-31B-turbo-TEE",
                "chuteId": "9ecb73cc-909b-5334-9cd8-74985945cff5",
                "confidentialCompute": True,
                "attestationNonce": posted.get("attestationNonce"),
                "keyConfigured": False,
                "stream": False,
                "instances": [
                    {
                        "instanceId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
                        "inFailedList": True,
                        "e2ePubkeyB64": made["pubkey"],
                        "quoteB64": made["matchingQuote"],
                        "dcapRan": True,
                        "dcapStatus": "UpToDate",
                        "debugDisabled": True,
                        "gpuRan": True,
                        "gpuOk": True,
                        "rsa": "passed",
                        "mrtd": "",
                        "reportDataHex": made["expected"],
                    },
                    {
                        "instanceId": "11111111-2222-4333-8444-555555555555",
                        "inFailedList": False,
                        "e2ePubkeyB64": made["pubkey"],
                        "quoteB64": made["matchingQuote"] if matching else made["emptyQuote"],
                        "dcapRan": False if matching else True,
                        "dcapStatus": "not-run" if matching else "UpToDate",
                        "debugDisabled": None if matching else True,
                        "gpuRan": False if matching else True,
                        "gpuOk": False if matching else True,
                        "rsa": "absent" if matching else "passed",
                        "mrtd": "",
                        "reportDataHex": made["expected"],
                    },
                ],
            }
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        page.route("**/v1/attestation", attestation)
        page.route("**/v1/channel", channel)
        page.route("**/v1/chutes/verify", verify)
        try:
            page.goto(WEB)
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'failed'",
                timeout=15000,
            )
            badge = page.get_by_test_id("security-badge")
            badge_text = badge.inner_text()
            if "Circuit breaker open" not in badge_text:
                fail(f"shape-valid fixture did not fuse: {badge_text}")
            if badge.get_attribute("data-channel") != "chutes":
                fail("badge is not marked as the Chutes channel")
            if page.get_by_test_id("chat-input").is_enabled():
                fail("question box stayed enabled")
            if page.get_by_test_id("send-button").is_enabled():
                fail("send stayed enabled")
            if counts["attestation"] != 0:
                fail(f"frontend fetched the demo attestation {counts['attestation']} time(s)")
            page.screenshot(path=str(EVIDENCE / "fused.png"))
            badge.click()
            page.get_by_test_id("auditor-drawer").wait_for()
            drawer_text = page.get_by_test_id("auditor-drawer").inner_text()
            if "Cryptographic attestation did not pass" not in drawer_text:
                fail("drawer did not say attestation failed")
            if "GPU attestation passed" in drawer_text or "cryptographic attestation passed" in drawer_text:
                fail("drawer claimed a cryptographic pass")
            if "mock-v1" in drawer_text or "Demo stub" in drawer_text or MOCK_FINGERPRINT in drawer_text:
                fail("drawer presented the demo enclave as Chutes")
            if "Intel TDX" not in drawer_text or "NVIDIA" not in drawer_text:
                fail("drawer omitted TDX or GPU status")
            page.screenshot(path=str(EVIDENCE / "drawer.png"))
            (EVIDENCE / "drawer.aria.txt").write_text(page.locator("body").aria_snapshot() + "\n", encoding="utf-8")
            page.get_by_role("button", name="Close").click()
            mode["value"] = "mismatch"
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'failed'",
                timeout=15000,
            )
            mismatch_text = page.get_by_test_id("security-badge").inner_text()
            if "Circuit breaker open" not in mismatch_text:
                fail("helper UpToDate claim with a bad binding lit or left the shield")
            if page.get_by_test_id("chat-input").is_enabled():
                fail("question box enabled after a binding mismatch")
            page.screenshot(path=str(EVIDENCE / "fused-binding.png"))
            page.get_by_test_id("security-badge").click()
            page.get_by_test_id("auditor-drawer").wait_for()
            mismatch_drawer = page.get_by_test_id("auditor-drawer").inner_text()
            if (
                "GPU attestation passed" in mismatch_drawer
                or "cryptographic attestation passed" in mismatch_drawer
                or "mock-v1" in mismatch_drawer
            ):
                fail("binding mismatch was described as a passed attestation")
            if "does not match" not in mismatch_drawer and "did not accept" not in mismatch_drawer:
                fail("drawer did not mention the rejected binding")
            page.screenshot(path=str(EVIDENCE / "drawer-binding.png"))
            if counts["chat"] != 0:
                fail(f"fused Chutes page sent {counts['chat']} chat request(s)")
            summary = {
                "feature": "chutes-fail-closed",
                "badgeFused": True,
                "bindingMismatchFused": True,
                "chatPosts": counts["chat"],
                "attestationFetches": counts["attestation"],
                "liveInference": False,
                "dcapExecuted": False,
                "gpuExecuted": False,
                "greenShieldFromFixture": False,
                "stream": False,
            }
            (EVIDENCE / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(f"evidence {EVIDENCE}")
        finally:
            page.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
