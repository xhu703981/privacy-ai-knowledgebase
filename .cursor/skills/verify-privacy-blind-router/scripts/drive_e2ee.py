"""Drive the commercial workbench: green/red shield, canary, and chain anchor.

Run from the repo root:
  python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
from js_host import JsHost  # noqa: E402

WEB = "http://127.0.0.1:4317"
CANARY = "CANARY-FINANCE-5501"
EVIDENCE = ROOT / ".cursor/skills/verify-privacy-blind-router/evidence/workbench"
ENV_KEYS = [
    "MOCK_MODE",
    "TEE_PROVIDER",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "PHALA_API_KEY",
    "PHALA_BASE_URL",
    "NEAR_AI_API_KEY",
    "NEAR_AI_BASE_URL",
    "ATTESTATION_URL",
    "ATTESTATION_API_KEY",
]


def fail(message: str) -> None:
    print(f"FAIL {message}", file=sys.stderr)
    raise SystemExit(1)


def python_bin() -> str:
    chosen = os.environ.get("PYTHON")
    venv = ROOT / "tee-enclave-mock" / ".venv" / "bin" / "python"
    if chosen:
        return chosen
    return str(venv if venv.is_file() else Path(sys.executable))


def probe(command: str, payload: dict | None = None) -> dict:
    proc = subprocess.run(
        [python_bin(), "-m", "tee_enclave.probe", command],
        cwd=ROOT,
        input=json.dumps(payload) if payload is not None else "",
        text=True,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "tee-enclave-mock" / "src")},
        check=False,
    )
    if proc.returncode != 0:
        fail((proc.stderr or f"{command} probe failed")[:400])
    return json.loads(proc.stdout)


def adapter_fallback() -> str:
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    try:
        os.environ["MOCK_MODE"] = "true"
        os.environ["TEE_PROVIDER"] = "openai-compatible"
        os.environ["LLM_API_KEY"] = "sk-test-not-real"
        os.environ["LLM_BASE_URL"] = "http://127.0.0.1:1/v1"
        forced = probe("complete", {"messages": [{"role": "user", "content": "Hello"}], "model": "deepseek-chat"})
        if forced.get("calledUpstream") is not False or forced.get("attempted"):
            fail("MOCK_MODE=true still attempted an upstream call")
        os.environ["MOCK_MODE"] = "false"
        os.environ["TEE_PROVIDER"] = "phala-redpill"
        os.environ.pop("PHALA_API_KEY", None)
        os.environ.pop("PHALA_BASE_URL", None)
        os.environ.pop("LLM_API_KEY", None)
        phala = probe("complete", {"messages": [{"role": "user", "content": "What does the policy say?"}], "model": "deepseek-chat"})
        if phala.get("calledUpstream") is not False or phala.get("stub") is not True or phala.get("attempted") != "phala-redpill":
            fail(f"Phala without credentials did not fall back honestly: {phala.get('attempted')}")
        if re.search(r"PHALA|NOT_WIRED|local stub", phala.get("content") or "", re.I):
            fail("Phala fallback answer contains an engineering banner")
        os.environ["TEE_PROVIDER"] = "near-ai"
        os.environ.pop("NEAR_AI_API_KEY", None)
        os.environ.pop("NEAR_AI_BASE_URL", None)
        near = probe("complete", {"messages": [{"role": "user", "content": "What does the policy say?"}], "model": "deepseek-chat"})
        if near.get("calledUpstream") is not False or near.get("stub") is not True or near.get("attempted") != "near-ai":
            fail(f"NEAR without credentials did not fall back honestly: {near.get('attempted')}")
        os.environ["ATTESTATION_URL"] = "http://127.0.0.1:1/attestation"
        os.environ["ATTESTATION_API_KEY"] = "not-a-real-key"
        remote = probe("remote")
        if remote.get("status") != "fallback":
            fail(f"dead attestation URL returned {remote.get('status')}, expected fallback")
        report = "\n".join([
            "MOCK_MODE=true with a key set: calledUpstream=false",
            "phala-redpill without credentials: stub fallback, attempted=phala-redpill",
            "near-ai without base URL or key: stub fallback, attempted=near-ai",
            "ATTESTATION_URL to a closed port: status=fallback, not fetched",
        ])
        (EVIDENCE / "fallback.txt").write_text(report + "\n", encoding="utf-8")
        print("ok  adapter fallback")
        return report
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    fallback_report = adapter_fallback()
    with JsHost() as host:
        page = host.new_page(1440, 900)
        network_bodies: list[str] = []
        chat_response: dict = {}

        def on_request(request):
            if request.method == "POST" and request.url == "http://127.0.0.1:8640/v1/chat/completions":
                network_bodies.append(request.post_data or "")

        def on_response(response):
            if response.request.method != "POST" or response.url != "http://127.0.0.1:8640/v1/chat/completions":
                return
            try:
                chat_response["body"] = response.json()
            except Exception:
                chat_response["body"] = None

        page.on("request", on_request)
        page.on("response", on_response)
        try:
            page.goto(WEB)
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'verified'",
                timeout=15000,
            )
            green = page.get_by_test_id("security-badge").inner_text()
            if "Hardware E2EE Verified" not in green:
                fail(f"green badge text: {green}")
            if page.get_by_test_id("chat-input").is_disabled():
                fail("question box disabled while the badge is green")
            if page.get_by_test_id("scenario-finance").is_disabled():
                fail("scenario card disabled while the badge is green")
            page.screenshot(path=str(EVIDENCE / "idle.png"))

            def tamper(route):
                upstream = route.fetch()
                payload = upstream.json()
                key = str(payload.get("encryptionPublicKey") or "")
                payload["encryptionPublicKey"] = f"{'B' if key.startswith('A') else 'A'}{key[1:]}"
                route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

            page.route("**/v1/attestation", tamper)
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'failed'",
                timeout=15000,
            )
            red = page.get_by_test_id("security-badge").inner_text()
            if "Circuit breaker open" not in red:
                fail(f"fused badge text: {red}")
            if not page.get_by_test_id("chat-input").is_disabled():
                fail("question box still enabled after tamper")
            if not page.get_by_test_id("send-button").is_disabled():
                fail("send still enabled after tamper")
            if not page.get_by_test_id("scenario-finance").is_disabled():
                fail("scenario card still enabled after tamper")
            page.screenshot(path=str(EVIDENCE / "fused.png"))
            page.unroute("**/v1/attestation")
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'verified'",
                timeout=15000,
            )
            fixture = EVIDENCE / "finance-note.txt"
            fixture.write_text("Finance reference code CANARY-FINANCE-5501 is recorded for the Q4 close.\n", encoding="utf-8")
            page.get_by_test_id("vault-status").click()
            page.get_by_test_id("vault-modal").wait_for()
            if page.get_by_test_id("vault-init").count():
                page.get_by_test_id("vault-passphrase").fill("vault-demo-passphrase")
                page.get_by_test_id("vault-init").click()
                page.get_by_test_id("vault-unlock").wait_for(timeout=15000)
            if page.get_by_test_id("vault-unlock").count():
                page.get_by_test_id("vault-passphrase").fill("vault-demo-passphrase")
                page.get_by_test_id("vault-unlock").click()
            page.get_by_test_id("vault-lock").wait_for(timeout=15000)
            page.get_by_role("button", name="Close vault").click()
            page.get_by_test_id("workspace-select").select_option("finance")
            page.wait_for_function("() => document.querySelector('#workspace-select')?.value === 'finance'")
            page.get_by_test_id("vault-status").click()
            page.get_by_test_id("vault-upload").set_input_files(str(fixture))
            page.locator('[data-testid="vault-doc"]').first.wait_for(timeout=15000)
            page.get_by_role("button", name="Close vault").click()
            page.get_by_test_id("scenario-finance").click()
            page.get_by_test_id("assistant-text").wait_for(timeout=20000)
            answer = page.get_by_test_id("assistant-text").inner_text()
            question = page.get_by_test_id("user-message").inner_text()
            mark = page.get_by_test_id("receipt-mark").inner_text()
            mark_state = page.get_by_test_id("receipt-mark").get_attribute("data-state")
            if CANARY not in answer:
                fail(f"answer missing restored canary: {answer[:180]}")
            if "local stub" in answer or "cafeteria stew" in answer:
                fail("answer includes an engineering banner")
            if "finance reference" not in question:
                fail("scenario card did not send the finance question")
            if mark_state != "verified" or mark.strip() != "[Verified E2EE]":
                fail(f"receipt mark {mark_state} {mark}")
            main_text = page.locator("main").inner_text()
            if re.search(r"X25519|Base64|8640|8641|mock-v1|MRENCLAVE", main_text, re.I):
                fail("engineering noise is visible on the conversation surface")
            if len(network_bodies) != 1:
                fail(f"expected one chat POST, saw {len(network_bodies)}")
            network_json = json.loads(network_bodies[0])
            if network_json.get("stream") is not False or not isinstance(network_json.get("messages"), str):
                fail("network body is not a stream:false ciphertext envelope")
            if CANARY in network_bodies[0] or "finance reference" in network_bodies[0]:
                fail("network body contains plaintext")
            router_log = (ROOT / ".run" / "router.log").read_text(encoding="utf-8")
            prefix = network_json["messages"][:48]
            if "[BLIND-ROUTER][CIPHERTEXT-ONLY]" not in router_log or prefix not in router_log:
                fail("router log is missing the ciphertext demo line for this request")
            if CANARY in router_log:
                fail("router log contains document plaintext")
            page.screenshot(path=str(EVIDENCE / "answer.png"))
            (EVIDENCE / "answer.aria.txt").write_text(page.locator("main").aria_snapshot() + "\n", encoding="utf-8")
            page.get_by_test_id("receipt-mark").click()
            page.get_by_test_id("auditor-drawer").wait_for()
            fingerprint = page.get_by_test_id("hardware-fingerprint").inner_text().strip()
            tx_hash = page.get_by_test_id("anchor-tx").inner_text().strip()
            anchor_status = page.get_by_test_id("anchor-status").inner_text()
            anchor_mode = page.get_by_test_id("anchor-mode").inner_text()
            plain = page.get_by_test_id("plaintext-compare").inner_text()
            cipher = page.get_by_test_id("ciphertext-compare").inner_text()
            source = page.get_by_test_id("inference-source").inner_text()
            if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                fail(f"fingerprint {fingerprint}")
            if not re.fullmatch(r"0x[0-9a-f]{64}", tx_hash):
                fail(f"anchor tx {tx_hash}")
            if "Verified" not in anchor_status:
                fail(f"anchor status {anchor_status}")
            if "simulated" not in anchor_mode.lower():
                fail(f"anchor mode {anchor_mode}")
            if CANARY not in plain:
                fail("drawer plaintext lost the canary")
            if CANARY in cipher:
                fail("drawer ciphertext block contains the canary")
            if "Demo stub" not in source:
                fail(f"inference source {source}")
            chat = chat_response.get("body")
            if not chat or not chat.get("receipt"):
                fail("chat response had no receipt")
            receipt_id = chat["receipt"]["body"]["receiptId"]
            request = urllib.request.Request(
                f"http://127.0.0.1:8640/v1/anchors/{receipt_id}",
                headers={"Authorization": "Bearer sk-demo-blind-router"},
            )
            with urllib.request.urlopen(request) as response:
                if response.status != 200:
                    fail(f"anchor lookup {response.status}")
                anchor_record = json.loads(response.read().decode("utf-8"))
            if anchor_record["txHash"] != tx_hash:
                fail("drawer tx hash does not match the ledger")
            compared = host.call(
                "return await mods.protocol.compareAnchor(arg.receipt, arg.record);",
                {"receipt": chat["receipt"], "record": anchor_record},
            )
            if compared != "verified":
                fail("compareAnchor rejected a fresh anchor")
            flipped = dict(anchor_record)
            flipped["receiptSha256"] = "ab" * 32
            mismatch = host.call(
                "return await mods.protocol.compareAnchor(arg.receipt, arg.record);",
                {"receipt": chat["receipt"], "record": flipped},
            )
            if mismatch != "mismatch":
                fail("compareAnchor missed a flipped receipt hash")
            instance = (ROOT / ".run" / "instance.env").read_text(encoding="utf-8")
            ledger_line = next((line for line in instance.splitlines() if line.startswith("ANCHOR_LEDGER=")), "")
            ledger_path = Path(ledger_line[len("ANCHOR_LEDGER="):]) if ledger_line else ROOT / "data" / "anchor-ledger.json"
            ledger = ledger_path.read_text(encoding="utf-8")
            if CANARY in ledger or prefix in ledger:
                fail("anchor ledger contains plaintext or ciphertext")
            unauthorized = urllib.request.Request(
                "http://127.0.0.1:8640/v1/usage",
                headers={"Authorization": "Bearer not-a-real-key"},
            )
            try:
                with urllib.request.urlopen(unauthorized) as response:
                    status = response.status
            except urllib.error.HTTPError as error:
                status = error.code
            if status != 401:
                fail(f"bad api key returned {status}")
            router_after = (ROOT / ".run" / "router.log").read_text(encoding="utf-8")
            if "not-a-real-key" in router_after or CANARY in router_after:
                fail("router log captured a rejected key or the canary")
            page.screenshot(path=str(EVIDENCE / "drawer.png"))
            (EVIDENCE / "drawer.aria.txt").write_text(page.locator("body").aria_snapshot() + "\n", encoding="utf-8")
            (EVIDENCE / "browser-network-request.json").write_text(json.dumps(network_json, indent=2) + "\n", encoding="utf-8")
            excerpt = "\n".join(
                line for line in router_after.splitlines()
                if "CIPHERTEXT-ONLY" in line or "[ANCHOR]" in line or "BLIND ROUTER" in line or line.startswith("========")
            )
            (EVIDENCE / "router-log-excerpt.txt").write_text(excerpt + "\n", encoding="utf-8")
            summary = {
                "feature": "commercial-workbench",
                "badgeVerified": True,
                "badgeFused": True,
                "question": "Which finance reference code is recorded?",
                "receiptState": mark_state,
                "messagesIsString": True,
                "stream": False,
                "ciphertextPrefix": prefix,
                "answerHasCanary": True,
                "routerLogHasCanary": False,
                "anchorTx": tx_hash,
                "anchorStatus": "verified",
                "anchorMismatchDetected": True,
                "unauthorizedStatus": 401,
                "fallback": fallback_report.split("\n"),
            }
            (EVIDENCE / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(f"evidence {EVIDENCE}")
        finally:
            page.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
