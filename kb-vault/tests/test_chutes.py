"""The user's vault calls Chutes directly. The database key stays local."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from urllib.parse import urlparse

os.environ["ENABLE_LOCAL_EMBEDDINGS"] = "false"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["VAULT_DIR"] = tempfile.mkdtemp(prefix="chutes-vault-")
os.environ["PORT"] = "8642"
os.environ.pop("CHUTES_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from kb_vault import chutes  # noqa: E402
from kb_vault.chutes import complete_chat  # noqa: E402
from kb_vault.main import app, vault  # noqa: E402

HOST = {"Host": "127.0.0.1:8642"}
PASSPHRASE = "user-passphrase-held-locally"


class _Response:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ChutesPrivacyTests(unittest.TestCase):
    def test_completion_goes_only_to_chutes(self) -> None:
        seen: list[str] = []

        def opener(request, timeout=120):
            seen.append(request.full_url)
            host = urlparse(request.full_url).hostname
            if host != "llm.chutes.ai":
                raise AssertionError(f"company host was contacted: {request.full_url}")
            self.assertNotIn(PASSPHRASE, request.data.decode("utf-8"))
            self.assertNotIn("dek-sentinel-should-not-travel", request.data.decode("utf-8"))
            body = json.dumps({"choices": [{"message": {"content": "The RSVP button is on the event page."}}]}).encode()
            return _Response(body)

        original = chutes.urlopen
        chutes.urlopen = opener
        try:
            answer = complete_chat(
                "cpk_user_owned",
                [{"role": "user", "content": "How do guests RSVP?"}],
            )
        finally:
            chutes.urlopen = original
        self.assertEqual(seen, ["https://llm.chutes.ai/v1/chat/completions"])
        self.assertIn("RSVP", answer)

    def test_ask_sends_the_prompt_and_not_the_database_key(self) -> None:
        client = TestClient(app, base_url="http://127.0.0.1:8642")
        created = client.post("/vault/init", json={"passphrase": PASSPHRASE}, headers=HOST)
        self.assertEqual(created.status_code, 200, created.text)
        unlocked = client.post("/vault/unlock", json={"passphrase": PASSPHRASE}, headers=HOST)
        self.assertEqual(unlocked.status_code, 200, unlocked.text)
        token = unlocked.json()["token"]
        auth = {**HOST, "Authorization": f"Bearer {token}"}
        uploaded = client.post(
            "/documents",
            data={"workspace_id": "general"},
            files={"file": ("policy.txt", b"Guests RSVP from the event page. Contact ada@example.com.", "text/plain")},
            headers=auth,
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        document_id = uploaded.json()["id"]
        deadline = time.time() + 10
        stage = ""
        while time.time() < deadline:
            polled = client.get(f"/documents/{document_id}/status", headers=auth)
            self.assertEqual(polled.status_code, 200, polled.text)
            stage = polled.json()["status"]
            if stage in {"indexed", "embedded", "failed"}:
                break
            time.sleep(0.05)
        self.assertIn(stage, {"indexed", "embedded"}, polled.text)
        dek_hex = bytes(vault._dek).hex()
        captured: dict[str, bytes | str] = {}

        def opener(request, timeout=120):
            host = urlparse(request.full_url).hostname
            if host != "llm.chutes.ai":
                raise AssertionError(f"company host was contacted: {request.full_url}")
            captured["url"] = request.full_url
            captured["body"] = request.data
            captured["authorization"] = request.get_header("Authorization") or ""
            return _Response(json.dumps({"choices": [{"message": {"content": "Use the RSVP button."}}]}).encode())

        original = chutes.urlopen
        chutes.urlopen = opener
        try:
            response = client.post(
                "/ask",
                json={
                    "workspace_id": "general",
                    "query": "How do guests RSVP?",
                    "top_k": 4,
                    "chutes_api_key": "cpk_user_owned",
                },
                headers=auth,
            )
        finally:
            chutes.urlopen = original
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("RSVP", response.json()["answer"])
        body = captured["body"].decode("utf-8")
        self.assertEqual(captured["url"], "https://llm.chutes.ai/v1/chat/completions")
        self.assertIn("How do guests RSVP?", body)
        self.assertIn("ada@example.com", body)
        self.assertNotIn(PASSPHRASE, body)
        self.assertNotIn(dek_hex, body)
        self.assertNotIn(PASSPHRASE, captured["authorization"])
        self.assertNotIn(dek_hex, captured["authorization"])
        self.assertTrue(str(captured["authorization"]).startswith("Bearer cpk_user_owned"))


if __name__ == "__main__":
    unittest.main()
