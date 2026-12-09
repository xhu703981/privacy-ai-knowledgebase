#!/usr/bin/env python3
"""Focused checks for the Python router and enclave.

Covers key refusal, ciphertext-only logs, attestation fail-closed, nonce binding,
a 409 that stays failed after three attempts, and a browser Web Crypto round trip.
Does not call Chutes and does not print a key.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEE_PY = ROOT / "tee-enclave-mock/.venv/bin/python"
ROUTER_PY = ROOT / "blind-router/.venv/bin/python"
TEE_SRC = ROOT / "tee-enclave-mock/src"
ROUTER_SRC = ROOT / "blind-router/src"
PIN = ROOT / "trust/pinned-public.json"
CANARY = "CANARY-PYPORT-4419"
SECRET_QUESTION = "SECRET-QUESTION-9911"
FORBIDDEN = [
    "TEE_KEY_SEED",
    "TEE_PRIVATE_KEY",
    "LLM_API_KEY",
    "PHALA_API_KEY",
    "NEAR_AI_API_KEY",
    "CHUTES_API_KEY",
    "CHUTES_KEY",
    "CHUTES_API_TOKEN",
    "CHUTES_KEY_DIR",
]


def fail(message: str) -> None:
    print(f"FAIL {message}", file=sys.stderr)
    raise SystemExit(1)


def clean_env(base: dict | None = None) -> dict:
    source = base if base is not None else os.environ
    cleaned = {}
    for key, value in source.items():
        if not isinstance(value, str):
            continue
        if "cpk_" in value:
            continue
        cleaned[key] = value
    for name in FORBIDDEN:
        cleaned.pop(name, None)
    return cleaned


def wait_health(url: str, proc: subprocess.Popen, log_path: Path) -> dict:
    last = ""
    for _ in range(80):
        if proc.poll() is not None:
            fail(f"{url} exited {proc.returncode}. log:\n{log_path.read_text(encoding='utf-8')[-2000:]}")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = str(exc)
            time.sleep(0.25)
    fail(f"{url} not ready ({last}). log:\n{log_path.read_text(encoding='utf-8')[-2000:]}")
    return {}


def stop(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)


def http_json(url: str, method: str = "GET", payload=None, headers=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"raw": raw}
        return exc.code, body


def main() -> None:
    if not TEE_PY.is_file() or not ROUTER_PY.is_file():
        fail("Python virtualenvs are missing. Run ./start.sh once or pip install the pinned requirements.")
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    derived = subprocess.run(
        [str(TEE_PY), "-m", "tee_enclave.keys"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**clean_env(), "PYTHONPATH": str(TEE_SRC), "TEE_KEY_SEED": "privacy-ai-blind-router-demo-v1"},
        check=False,
    )
    if derived.returncode != 0:
        fail(derived.stderr[-400:])
    material = json.loads(derived.stdout)
    for field in ("encryptionPublicKey", "verifyingKey", "mrEnclave", "mrSigner", "hardwareFingerprint"):
        if material[field] != pin[field]:
            fail(f"derived {field} does not match the pinned trust file")
    if "x_private" in derived.stdout or "ed_private" in derived.stdout:
        fail("public key command printed private key material")
    print("ok  pinned public keys")

    refused = subprocess.run(
        [str(ROUTER_PY), "-c", "import blind_router.main"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**clean_env(), "PYTHONPATH": str(ROUTER_SRC), "CHUTES_API_KEY": "cpk_test-not-a-secret", "PORT": "0"},
        check=False,
    )
    if refused.returncode != 1:
        fail(f"router with a Chutes key exited {refused.returncode}")
    if "cpk_test-not-a-secret" in refused.stdout or "cpk_test-not-a-secret" in refused.stderr:
        fail("router refusal printed the key")
    if "BLIND-ROUTER][REFUSE]" not in refused.stderr:
        fail("router refusal line missing")
    print("ok  router refuses a key without printing it")

    binding = subprocess.run(
        [str(TEE_PY), "-c", """
import base64, json, os
os.environ["CHUTES_API_KEY"] = "unit-test-key"
from tee_enclave.chutes.decide import decide_instance
from tee_enclave.chutes.session import invoke_chutes_ciphertext
quote = b"\\x00" * 700
decision = decide_instance({
    "confidentialCompute": True,
    "inFailedList": False,
    "attestationNonce": "ab" * 32,
    "e2ePubkeyB64": "aaaa",
    "quoteBytes": quote,
    "dcapRan": True,
    "dcapStatus": "error",
    "debugDisabled": None,
    "gpuRan": False,
    "gpuOk": False,
    "rsa": "absent",
})
assert decision["accepted"] is False
assert "dcap-status" in decision["reasons"]
assert "UpToDate" != decision.get("dcapStatus", "error")
instance = "47fad95b-1111-4111-8111-111111111111"
body = {
    "stream": False,
    "e2ePath": "/v1/chat/completions",
    "chuteId": "11111111-2222-4333-8444-555555555555",
    "instanceId": instance,
    "ciphertext": base64.b64encode(b"a" * 1116).decode(),
}
codes = []
for _ in range(3):
    result = invoke_chutes_ciphertext(body)
    codes.append((result["http"], result["body"].get("error")))
    assert result["http"] == 409
    assert result["body"]["error"] == "instance_unavailable"
fourth = invoke_chutes_ciphertext(body)
assert fourth["http"] == 409
print(json.dumps({"accepted": decision["accepted"], "reasons": decision["reasons"], "attempts": codes}))
"""],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**clean_env(), "PYTHONPATH": str(TEE_SRC), "TEE_PROVIDER": "chutes"},
        check=False,
    )
    if binding.returncode != 0:
        fail(binding.stderr[-800:] or binding.stdout[-400:])
    if "unit-test-key" in binding.stdout or "unit-test-key" in binding.stderr:
        fail("nonce test printed the stand-in key")
    print("ok  synthetic attestation rejected and three 409 attempts stay closed")

    work = Path(tempfile.mkdtemp(prefix="pabr-py-"))
    tee_log = work / "tee.log"
    router_log = work / "router.log"
    chutes_log = work / "chutes.log"
    tee_proc = None
    router_proc = None
    chutes_proc = None
    try:
        tee_env = {
            **clean_env(),
            "PYTHONPATH": str(TEE_SRC),
            "PYTHONUNBUFFERED": "1",
            "PORT": "18641",
            "PIN_FILE": str(PIN),
            "TEE_KEY_SEED": "privacy-ai-blind-router-demo-v1",
            "TEE_PROVIDER": "mock",
        }
        tee_proc = subprocess.Popen(
            [str(TEE_PY), "-m", "uvicorn", "tee_enclave.app:app", "--app-dir", str(TEE_SRC), "--host", "127.0.0.1", "--port", "18641", "--log-level", "warning"],
            cwd=ROOT,
            env=tee_env,
            stdout=tee_log.open("w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        health = wait_health("http://127.0.0.1:18641/health", tee_proc, tee_log)
        if health.get("service") != "tee-enclave-mock" or health.get("holdsPrivateKey") is not True:
            fail(f"enclave health {health}")
        router_env = {
            **clean_env(),
            "PYTHONPATH": str(ROUTER_SRC),
            "PYTHONUNBUFFERED": "1",
            "PORT": "18640",
            "TEE_UPSTREAM": "http://127.0.0.1:18641",
            "DEMO_API_KEY": "sk-demo-blind-router",
            "USAGE_FILE": str(work / "usage.json"),
            "ANCHOR_LEDGER": str(work / "ledger.json"),
        }
        router_proc = subprocess.Popen(
            [str(ROUTER_PY), "-m", "uvicorn", "blind_router.main:app", "--app-dir", str(ROUTER_SRC), "--host", "127.0.0.1", "--port", "18640", "--log-level", "warning"],
            cwd=ROOT,
            env=router_env,
            stdout=router_log.open("w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        router_health = wait_health("http://127.0.0.1:18640/health", router_proc, router_log)
        if router_health.get("holdsPrivateKey") is not False or router_health.get("plaintextLogged") is not False:
            fail(f"router health {router_health}")
        status, rejected = http_json(
            "http://127.0.0.1:18640/v1/chat/completions",
            "POST",
            {"stream": False, "messages": [{"role": "user", "content": SECRET_QUESTION}]},
            {"Authorization": "Bearer sk-demo-blind-router", "Content-Type": "application/json"},
        )
        if status != 400 or rejected.get("error") != "plaintext_rejected":
            fail(f"plaintext array was not rejected: {status} {rejected}")
        router_text = router_log.read_text(encoding="utf-8")
        if SECRET_QUESTION in router_text:
            fail("router log contains the rejected question")
        print("ok  plaintext array rejected and not logged")

        dev_python = ROOT / ".venv" / "bin" / "python"
        trip = subprocess.run(
            [str(dev_python if dev_python.is_file() else Path(sys.executable)), "scripts/py_service_roundtrip.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env={
                **clean_env(),
                "ROUTER_URL": "http://127.0.0.1:18640",
                "TEE_URL": "http://127.0.0.1:18641",
                "PIN_FILE": str(PIN),
                "CANARY": CANARY,
                "DEMO_API_KEY": "sk-demo-blind-router",
            },
            check=False,
        )
        if trip.returncode != 0:
            fail(trip.stdout[-500:] + trip.stderr[-500:])
        result = json.loads(trip.stdout.strip().splitlines()[-1])
        if not result.get("ok") or not result.get("includesCanary") or not result.get("receiptChecked"):
            fail(f"round trip {result}")
        if result.get("quoteFormat") != "mock-v1":
            fail(f"quote format {result.get('quoteFormat')}")
        if result.get("anchor") != "anchored" or result.get("anchorMode") != "simulated":
            fail(f"anchor headers {result}")
        if CANARY in trip.stdout:
            fail("round-trip output printed the canary")
        router_text = router_log.read_text(encoding="utf-8")
        tee_text = tee_log.read_text(encoding="utf-8")
        if "[BLIND-ROUTER][CIPHERTEXT-ONLY]" not in router_text:
            fail("router log is missing the ciphertext-only tag")
        if CANARY in router_text or SECRET_QUESTION in router_text:
            fail("router log contains plaintext")
        if CANARY in tee_text:
            fail("enclave log contains the question")
        if "Decrypted inside the enclave" not in tee_text or "chars=" not in tee_text:
            fail("enclave log is missing the length-only decrypt line")
        ledger = (work / "ledger.json").read_text(encoding="utf-8")
        if CANARY in ledger:
            fail("anchor ledger contains plaintext")
        print("ok  browser crypto round trip, ciphertext-only log, simulated anchor")

        chutes_env = {
            **clean_env(),
            "PYTHONPATH": str(TEE_SRC),
            "PYTHONUNBUFFERED": "1",
            "PORT": "18651",
            "PIN_FILE": str(PIN),
            "TEE_KEY_SEED": "privacy-ai-blind-router-demo-v1",
            "TEE_PROVIDER": "chutes",
            "MOCK_MODE": "true",
        }
        chutes_proc = subprocess.Popen(
            [str(TEE_PY), "-m", "uvicorn", "tee_enclave.app:app", "--app-dir", str(TEE_SRC), "--host", "127.0.0.1", "--port", "18651", "--log-level", "warning"],
            cwd=ROOT,
            env=chutes_env,
            stdout=chutes_log.open("w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        chutes_health = wait_health("http://127.0.0.1:18651/health", chutes_proc, chutes_log)
        if chutes_health.get("channel") != "chutes" or chutes_health.get("inference") != "chutes":
            fail(f"chutes health {chutes_health}")
        attest_status, attest_body = http_json("http://127.0.0.1:18651/v1/attestation")
        if attest_status != 409 or attest_body.get("error") != "chutes_channel":
            fail(f"chutes attestation {attest_status} {attest_body}")
        if pin["encryptionPublicKey"] in json.dumps(attest_body):
            fail("chutes attestation published the demo public key")
        infer_status, infer_body = http_json(
            "http://127.0.0.1:18651/v1/inference",
            "POST",
            {"stream": False, "messages": "aaaa", "nonce": "aaaa", "ephemeralPublicKey": "aaaa"},
        )
        if infer_status != 409 or infer_body.get("error") != "chutes_channel":
            fail(f"chutes inference {infer_status} {infer_body}")
        chutes_text = chutes_log.read_text(encoding="utf-8")
        if "does not decrypt" not in chutes_text:
            fail("chutes process did not log the decrypt refusal")
        print("ok  chutes channel fails closed without the demo key")
    finally:
        stop(chutes_proc)
        stop(router_proc)
        stop(tee_proc)

    print("python service checks passed")


if __name__ == "__main__":
    main()
