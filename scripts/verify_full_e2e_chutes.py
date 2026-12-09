"""Browser half of the four-service Chutes check.

The shell starts the stack and passes fixture paths. This file does not read the API key.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_host import JsHost  # noqa: E402

WEB = os.environ.get("WEB_URL") or "http://127.0.0.1:4317"
CANARY = os.environ.get("CHUTES_LIVE_CANARY") or "CANARY-LIVE-E2E-5521"
PASSPHRASE = os.environ.get("VAULT_PASSPHRASE") or "vault-demo-passphrase"
PDF_PATH = os.environ.get("E2E_PDF") or ""
XLSX_PATH = os.environ.get("E2E_XLSX") or ""
CLAUSE_NEEDLE = "250,000"
FAILED = 0


def report(ok: bool, name: str, detail: str = "") -> None:
    global FAILED
    line = f"{'PASS' if ok else 'FAIL'} {name}{(' ' + detail) if detail else ''}"
    if ok:
        print(line)
    else:
        FAILED += 1
        print(line, file=sys.stderr)


def blob_bytes(body: str) -> int:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload.get("ciphertext"), str):
        return 0
    return len(base64.b64decode(payload["ciphertext"]))


def clip(text: str) -> str:
    return " ".join(text.split())[:300]


def main() -> int:
    global FAILED
    if not PDF_PATH or not XLSX_PATH or not Path(PDF_PATH).is_file() or not Path(XLSX_PATH).is_file():
        report(False, "fixtures", "pdf and xlsx paths are missing")
        return 1
    shot_dir = Path.cwd() / "evidence" / "live"
    shot_dir.mkdir(parents=True, exist_ok=True)
    with JsHost() as host:
        page = host.new_page(1440, 960)
        network_bodies: list[str] = []

        def save_shot(name: str) -> None:
            page.screenshot(path=str(shot_dir / name))
            print(f"screenshot {name}")

        def on_request(request):
            if request.method == "POST" and "/v1/chat/completions" in request.url:
                network_bodies.append(request.post_data or "")

        page.on("request", on_request)

        def unlock_and_upload() -> None:
            page.get_by_test_id("vault-status").click()
            page.get_by_test_id("vault-modal").wait_for()
            if page.get_by_test_id("vault-init").count():
                page.get_by_test_id("vault-passphrase").fill(PASSPHRASE)
                page.get_by_test_id("vault-init").click()
                page.get_by_test_id("vault-unlock").wait_for(timeout=20000)
            if page.get_by_test_id("vault-unlock").count():
                page.get_by_test_id("vault-passphrase").fill(PASSPHRASE)
                page.get_by_test_id("vault-unlock").click()
            page.get_by_test_id("vault-lock").wait_for(timeout=30000)
            stored = page.evaluate("() => ({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) })")
            if stored["local"] or stored["session"]:
                raise RuntimeError("the vault session was written to browser storage")
            page.get_by_role("button", name="Close vault").click()
            page.get_by_test_id("workspace-select").select_option("general")
            page.get_by_test_id("vault-status").click()
            for file_path in (PDF_PATH, XLSX_PATH):
                name = Path(file_path).name
                before = page.locator('[data-testid="vault-doc"]').count()
                page.get_by_test_id("vault-upload").set_input_files(file_path)
                page.locator('[data-testid="vault-doc"]').nth(before).wait_for(timeout=90000)
                listed = page.locator('[data-testid="vault-doc"]').all_inner_texts()
                if not any(name in text for text in listed):
                    raise RuntimeError(f"upload was not indexed: {name}")
            page.get_by_role("button", name="Close vault").click()

        def ask(question: str, label: str) -> dict:
            before = len(network_bodies)
            answers_before = page.get_by_test_id("assistant-text").count()
            started = time.time()
            page.get_by_test_id("chat-input").fill(question)
            page.get_by_test_id("send-button").click()
            try:
                page.wait_for_function(
                    """(prior) => {
                      const answers = document.querySelectorAll('[data-testid="assistant-text"]').length;
                      const error = document.querySelector('[data-testid="chat-error"]');
                      return answers > prior || Boolean(error && error.textContent && error.textContent.trim());
                    }""",
                    arg=answers_before,
                    timeout=240000,
                )
            except Exception as error:
                print(f"latency_ms {int((time.time() - started) * 1000)}")
                print(f"{label}-answer-text none")
                save_shot(f"{label}-answer.png")
                raise error
            elapsed = int((time.time() - started) * 1000)
            print(f"latency_ms {elapsed}")
            turn = page.get_by_test_id("chutes-turn")
            present = turn.count() > 0
            attempts = (turn.get_attribute("data-attempts") or "0") if present else "0"
            served = (turn.get_attribute("data-served-instance") or "none") if present else "none"
            attest_ms = (turn.get_attribute("data-attest-ms") or "none") if present else "none"
            invoke_ms = (turn.get_attribute("data-invoke-ms") or "none") if present else "none"
            print(f"attempts={attempts} served-instance={served or 'none'}")
            print(f"timing attest_ms={attest_ms} invoke_ms={invoke_ms}")
            if page.get_by_test_id("chat-error").count():
                reason = " ".join(page.get_by_test_id("chat-error").inner_text().split())
                print(f"{label}-answer-text none")
                save_shot(f"{label}-answer.png")
                raise RuntimeError(reason or "chat failed")
            answer = page.get_by_test_id("assistant-text").last.inner_text()
            print(f"{label}-answer-text {clip(answer)}")
            save_shot(f"{label}-answer.png")
            body = network_bodies[-1] if network_bodies else ""
            return {
                "answer": answer,
                "body": body,
                "elapsed": elapsed,
                "posts": len(network_bodies) - before,
                "attempts": attempts,
                "served": served,
            }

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
            model_named = "google/gemma-4-31B-turbo-TEE" in drawer
            report(attested and "Intel TDX DCAP: ran, status UpToDate" in drawer, "dcap-uptodate")
            report(attested and "NVIDIA GPU: ran and passed" in drawer, "gpu-attestation")
            report(attested and "the browser recomputed the same value" in drawer, "report-data-binding")
            report(attested and model_named and "mock-v1" not in drawer.lower(), "live-model", "google/gemma-4-31B-turbo-TEE" if model_named else "model-missing")
            accepted_text = page.get_by_test_id("accepted-instance").inner_text().strip()
            accepted_match = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", accepted_text, re.I)
            accepted_id = accepted_match.group(0) if accepted_match else ""
            report(attested and bool(accepted_id), "accepted-instance", accepted_id or accepted_text)
            print(f"accepted-instance {accepted_id or 'missing'}")
            page.get_by_role("button", name="Close").click()
            if not attested:
                report(False, "canary-answer", "not sent because attestation did not pass")
                report(False, "semantic-answer", "not sent because attestation did not pass")
            else:
                unlock_and_upload()
                canary_turn = ask("Which live reference code is recorded?", "canary")
                canary_posted = False
                try:
                    payload = json.loads(canary_turn["body"])
                    canary_posted = (
                        1 <= canary_turn["posts"] <= 3
                        and payload.get("stream") is False
                        and payload.get("provider") == "chutes"
                        and isinstance(payload.get("ciphertext"), str)
                        and CANARY not in canary_turn["body"]
                        and "indemnification" not in canary_turn["body"]
                    )
                except json.JSONDecodeError:
                    canary_posted = False
                report(canary_posted, "ciphertext-request", f"posts={canary_turn['posts']} attempts={canary_turn['attempts']} served-instance={canary_turn['served']} blob_bytes={blob_bytes(canary_turn['body'])}")
                size = blob_bytes(canary_turn["body"])
                report(0 < size <= 65536, "request-blob-size", f"bytes={size}")
                report(CANARY in canary_turn["answer"], "canary-answer")
                print(f"latency_ms canary={canary_turn['elapsed']}")
                page.get_by_test_id("receipt-mark").last.click()
                page.get_by_test_id("auditor-drawer").wait_for(timeout=10000)
                save_shot("canary-drawer.png")
                mode = " ".join(page.get_by_test_id("retrieval-mode").inner_text().split())
                inference = page.get_by_test_id("inference-source")
                provider = inference.get_attribute("data-provider")
                fallback = inference.get_attribute("data-fallback")
                prompt_tokens = inference.get_attribute("data-prompt-tokens")
                completion_tokens = inference.get_attribute("data-completion-tokens")
                inference_text = " ".join(inference.inner_text().split())
                report(mode == "Retrieval Mode Hybrid: BM25 + Local ONNX", "retrieval-mode", mode)
                report(provider == "chutes" and fallback == "false" and "google/gemma-4-31B-turbo-TEE" in inference_text, "chutes-answered", f"provider={provider} fallback={fallback}")
                if prompt_tokens and completion_tokens:
                    prompt = int(prompt_tokens)
                    completion = int(completion_tokens)
                    usd = (prompt / 1_000_000) * 0.12 + (completion / 1_000_000) * 0.37
                    print(f"usage prompt_tokens={prompt} completion_tokens={completion} approximate_usd={usd:.6f}")
                else:
                    print("usage=not-returned")
                page.get_by_role("button", name="Close").click()
                semantic_turn = ask("What is our maximum financial payout exposure?", "semantic")
                semantic_posted = False
                try:
                    payload = json.loads(semantic_turn["body"])
                    semantic_posted = (
                        1 <= semantic_turn["posts"] <= 3
                        and payload.get("provider") == "chutes"
                        and CLAUSE_NEEDLE not in semantic_turn["body"]
                        and "indemnification" not in semantic_turn["body"]
                    )
                except json.JSONDecodeError:
                    semantic_posted = False
                report(semantic_posted, "semantic-ciphertext", f"blob_bytes={blob_bytes(semantic_turn['body'])}")
                semantic_size = blob_bytes(semantic_turn["body"])
                report(0 < semantic_size <= 65536, "semantic-blob-size", f"bytes={semantic_size}")
                grounded = (
                    CLAUSE_NEEDLE in semantic_turn["answer"]
                    or "250000" in semantic_turn["answer"]
                    or "Clause 9.2" in semantic_turn["answer"]
                )
                report(grounded, "semantic-answer")
                print(f"latency_ms semantic={semantic_turn['elapsed']}")
                page.get_by_test_id("receipt-mark").last.click()
                page.get_by_test_id("auditor-drawer").wait_for(timeout=10000)
                save_shot("semantic-drawer.png")
                second = page.get_by_test_id("inference-source")
                report(second.get_attribute("data-fallback") == "false" and second.get_attribute("data-provider") == "chutes", "semantic-not-mock")
        except Exception as error:
            report(False, "live-ui", str(error)[:300] if str(error) else "browser check failed")
        finally:
            page.close()
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
