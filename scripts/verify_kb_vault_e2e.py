"""Browser proof for the encrypted vault.

The answer is produced by the mock enclave stub. This machine has no Chutes key,
so this does not prove a live Chutes round trip.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = os.environ.get("WEB_URL") or "http://127.0.0.1:4317"
CANARY = "CANARY-PDF-8841"
EVIDENCE = ROOT / "evidence" / "kb-vault"
ARTIFACTS = Path("/opt/cursor/artifacts")
FAILURES: list[str] = []


def report(ok: bool, name: str, detail: str = "") -> None:
    line = f"{'PASS' if ok else 'FAIL'} {name}{'' if ok or not detail else ': ' + detail}"
    print(line)
    if not ok:
        FAILURES.append(line)


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with JsHost() as host:
        page = host.new_page(1440, 900)
        network_bodies: list[str] = []
        vault_calls: list[dict] = []

        def on_chat(request):
            if request.method == "POST" and request.url == "http://127.0.0.1:8640/v1/chat/completions":
                network_bodies.append(request.post_data or "")

        page.on("request", on_chat)

        def shot(name: str) -> None:
            file = EVIDENCE / name
            page.screenshot(path=str(file))
            shutil.copyfile(file, ARTIFACTS / name)

        try:
            page.goto(WEB)
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"security-badge\"]')?.getAttribute('data-state') === 'verified'",
                timeout=20000,
            )

            def on_vault(request):
                url = request.url
                if ":8642/" not in url:
                    return
                if re.search(r"/(health|vault/status|vault/init|vault/unlock)(?:\?|$)", url):
                    return
                vault_calls.append({"url": url, "authorization": request.headers.get("authorization") or ""})

            page.on("request", on_vault)
            page.get_by_test_id("vault-status").wait_for()
            page.get_by_test_id("workspace-select").wait_for()
            idle_status = page.get_by_test_id("vault-status").inner_text()
            shot("kb-idle.png")
            page.get_by_test_id("vault-status").click()
            page.get_by_test_id("vault-modal").wait_for()
            shot("kb-vault-modal.png")
            if page.get_by_test_id("vault-unlock").count():
                page.get_by_test_id("vault-passphrase").fill("vault-demo-passphrase")
                page.get_by_test_id("vault-unlock").click()
            page.get_by_test_id("vault-lock").wait_for(timeout=20000)
            stored = page.evaluate("() => ({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) })")
            if stored["local"] or stored["session"]:
                raise RuntimeError("the vault session was written to browser storage")
            page.get_by_role("button", name="Close vault").click()
            page.get_by_test_id("workspace-select").select_option("legal")
            page.wait_for_function("() => document.querySelector('#workspace-select')?.value === 'legal'")
            page.get_by_test_id("scenario-policy").click()
            page.get_by_test_id("assistant-text").wait_for(timeout=20000)
            answer = page.get_by_test_id("assistant-text").inner_text()
            sources = page.get_by_test_id("source-tag").all_inner_texts()
            shot("kb-answer.png")
            page.get_by_test_id("receipt-mark").click()
            page.get_by_test_id("auditor-drawer").wait_for()
            drawer = page.get_by_test_id("auditor-drawer").inner_text()
            rows = page.get_by_test_id("chunk-provenance-row").all_inner_texts()
            pdf_row = next((row for row in rows if "acme-policy.pdf" in row and "p. 2" in row), "")
            sha_match = re.search(r"[0-9a-f]{64}", pdf_row)
            sha = sha_match.group(0) if sha_match else ""
            shot("kb-drawer.png")
            router_log = (ROOT / ".run" / "router.log").read_text(encoding="utf-8")
            instance = (ROOT / ".run" / "instance.env").read_text(encoding="utf-8")
            ledger_line = next((line for line in instance.splitlines() if line.startswith("ANCHOR_LEDGER=")), "")
            ledger_path = Path(ledger_line[len("ANCHOR_LEDGER="):]) if ledger_line else ROOT / "data" / "anchor-ledger.json"
            ledger = ledger_path.read_text(encoding="utf-8") if ledger_path.is_file() else ""
            wire = "\n".join(network_bodies)
            answer_ok = CANARY in answer and "local stub" not in answer.lower()
            source_ok = any("acme-policy.pdf" in source and "p. 2" in source for source in sources)
            sha_ok = bool(re.fullmatch(r"[0-9a-f]{64}", sha)) and sha in drawer
            router_ok = CANARY not in router_log and "[BLIND-ROUTER][CIPHERTEXT-ONLY]" in router_log and CANARY not in wire
            ledger_ok = CANARY not in ledger
            vault_auth_ok = bool(vault_calls) and all(call["authorization"].startswith("Bearer ") and "token=" not in call["url"] for call in vault_calls)
            e2e_ok = answer_ok and source_ok and sha_ok and router_ok and ledger_ok and vault_auth_ok
            report(e2e_ok, "6-e2e-blind-routing", f"answer={str(answer_ok).lower()} source={str(source_ok).lower()} sha={str(sha_ok).lower()} router={str(router_ok).lower()} ledger={str(ledger_ok).lower()} vaultAuth={str(vault_auth_ok).lower()}")
            print("e2e channel: mock enclave. No Chutes API key is present, so live Chutes inference was not run.")
            print(f"idle vault status: {idle_status.replace(chr(10), ' | ')}")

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
                timeout=20000,
            )
            fused = page.get_by_test_id("security-badge").inner_text()
            shot("kb-fused.png")
            report("Circuit breaker open" in fused, "fused-screenshot", fused)
        except Exception as error:
            report(False, "6-e2e-blind-routing", str(error))
        finally:
            page.close()
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
