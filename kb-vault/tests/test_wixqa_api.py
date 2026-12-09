"""Question a Wix help article through the vault API and the blind router.

The vault test client is the same FastAPI app as port 8642. The router and the
mock enclave are the same processes as ports 8640 and 8641, on spare ports.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["VAULT_DIR"] = tempfile.mkdtemp(prefix="wixqa-vault-")
os.environ["PORT"] = "8642"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from kb_vault.main import app  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SAMPLE = REPO / "data" / "wixqa" / "sample_corpus.json"
PY = sys.executable
HOST = {"Host": "127.0.0.1:8642"}


def _passage_block(chunks: list[dict]) -> str:
    parts = []
    for index, chunk in enumerate(chunks, start=1):
        score = float(chunk.get("score") or 0)
        parts.append(
            f"--- passage {index} | {chunk['filename']} | {chunk['location']} | {chunk['chunk_sha256']} | {score:.2f} ---\n{chunk['text']}"
        )
    return "\n\n".join(parts)


def _wait(url: str, proc: subprocess.Popen, log_path: Path) -> dict:
    deadline = time.time() + 25
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        try:
            response = httpx.get(url, timeout=1.0)
            if response.status_code == 200:
                return response.json()
            last = response.text[:300]
        except httpx.HTTPError as exc:
            last = str(exc)
        time.sleep(0.2)
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:] if log_path.is_file() else ""
    raise AssertionError(f"service did not become healthy: {last}\n{tail}")


class WixqaApiTests(unittest.TestCase):
    def test_retrieve_then_router_quotes_the_article(self) -> None:
        records = json.loads(SAMPLE.read_text(encoding="utf-8"))
        client = TestClient(app, base_url="http://127.0.0.1:8642")
        init = client.post("/vault/init", json={"passphrase": "wixqa-demo-passphrase"}, headers=HOST)
        self.assertEqual(init.status_code, 200, init.text)
        unlocked = client.post("/vault/unlock", json={"passphrase": "wixqa-demo-passphrase"}, headers=HOST)
        self.assertEqual(unlocked.status_code, 200, unlocked.text)
        token = unlocked.json()["token"]
        auth = {**HOST, "Authorization": f"Bearer {token}"}

        for record in records:
            raw = (record.get("contents") or "").encode("utf-8")
            filename = f"wix-{record['id']}.txt"
            stored = client.post(
                "/documents",
                data={"workspace_id": "general"},
                files={"file": (filename, raw, "text/plain")},
                headers=auth,
            )
            self.assertEqual(stored.status_code, 200, stored.text)

        question = "How do guests RSVP for a Wix event that has no tickets?"
        retrieved = client.post(
            "/retrieve",
            json={"workspace_id": "general", "query": question, "top_k": 4},
            headers=auth,
        )
        self.assertEqual(retrieved.status_code, 200, retrieved.text)
        body = retrieved.json()
        self.assertTrue(body["chunks"], body)
        top = body["chunks"][0]["text"]
        self.assertIn("RSVP", top)

        work = Path(tempfile.mkdtemp(prefix="wixqa-router-"))
        tee_log = work / "tee.log"
        router_log = work / "router.log"
        tee_proc = None
        router_proc = None
        try:
            tee_env = {
                **os.environ,
                "PYTHONPATH": str(REPO / "tee-enclave-mock" / "src"),
                "PORT": "18741",
                "TEE_PROVIDER": "mock",
                "TEE_KEY_SEED": "privacy-ai-blind-router-demo-v1",
                "ENABLE_LOCAL_EMBEDDINGS": "false",
            }
            tee_env.pop("VAULT_DIR", None)
            tee_proc = subprocess.Popen(
                [PY, "-m", "uvicorn", "tee_enclave.app:app", "--host", "127.0.0.1", "--port", "18741", "--log-level", "warning"],
                cwd=str(REPO),
                env=tee_env,
                stdout=tee_log.open("w"),
                stderr=subprocess.STDOUT,
            )
            _wait("http://127.0.0.1:18741/health", tee_proc, tee_log)
            report = httpx.get("http://127.0.0.1:18741/v1/attestation", timeout=5).json()
            router_env = {
                **os.environ,
                "PYTHONPATH": str(REPO / "blind-router" / "src"),
                "PORT": "18740",
                "TEE_UPSTREAM": "http://127.0.0.1:18741",
                "DEMO_API_KEY": "sk-demo-blind-router",
                "USAGE_FILE": str(work / "usage.json"),
                "ANCHOR_LEDGER": str(work / "ledger.json"),
            }
            for forbidden in ("LLM_API_KEY", "OPENAI_API_KEY", "CHUTES_API_KEY", "TEE_PRIVATE_KEY", "TEE_KEY_SEED"):
                router_env.pop(forbidden, None)
            router_proc = subprocess.Popen(
                [PY, "-m", "uvicorn", "blind_router.main:app", "--host", "127.0.0.1", "--port", "18740", "--log-level", "warning"],
                cwd=str(REPO),
                env=router_env,
                stdout=router_log.open("w"),
                stderr=subprocess.STDOUT,
            )
            health = _wait("http://127.0.0.1:18740/health", router_proc, router_log)
            self.assertIs(health.get("holdsPrivateKey"), False)
            self.assertIs(health.get("plaintextLogged"), False)

            sys.path.insert(0, str(REPO / "tee-enclave-mock" / "src"))
            from tee_enclave.protocol import REQUEST_INFO, RESPONSE_INFO, b64, b64_bytes, generate_ephemeral, open_seal, seal

            private, public = generate_ephemeral()
            system = (
                "You are a confidential enterprise assistant. Answer only from the passages below.\n\n"
                + _passage_block(body["chunks"])
            )
            inner = {
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": question},
                ],
                "model": "local-stub",
            }
            their = b64_bytes(report["encryptionPublicKey"])
            sealed = seal(private, their, inner, public, REQUEST_INFO)
            response = httpx.post(
                "http://127.0.0.1:18740/v1/chat/completions",
                json={
                    "stream": False,
                    "model": "local-stub",
                    "ephemeralPublicKey": b64(public),
                    "nonce": sealed["nonce"],
                    "messages": sealed["ciphertext"],
                },
                headers={"Authorization": "Bearer sk-demo-blind-router"},
                timeout=30,
            )
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            opened = open_seal(private, their, payload["nonce"], payload["ciphertext"], public, RESPONSE_INFO)
            answer = opened["content"]
            self.assertIn("From the company knowledge base", answer)
            self.assertIn("RSVP", answer)
            router_text = router_log.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(question, router_text)
            self.assertNotIn("RSVP", router_text)
            self.assertIn("CIPHERTEXT-ONLY", router_text)
        finally:
            for proc in (router_proc, tee_proc):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()


if __name__ == "__main__":
    unittest.main()
