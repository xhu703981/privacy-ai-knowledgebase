---
name: verify-privacy-blind-router
description: Drive the Privacy AI Blind Router commercial workbench at http://127.0.0.1:4317 and prove the green shield, fail-closed fuse, ciphertext-only router log, receipt anchor, and the Chutes TEE fail-closed path. Use when changing the chat UI, security badge, auditor drawer, local retrieval, signed receipt, chain anchor, MOCK_MODE, Chutes verification, or the router/TEE passthrough.
---

# Verify Privacy AI Blind Router

The primary surface is the commercial workbench, a Vite React app. The blind router (`:8640`) and tee-enclave-mock (`:8641`) are Python services. The workbench stays TypeScript because encryption runs in the browser. This skill launches the local stack from `./start.sh`, not Docker Compose. Compose uses the same ports; do not start it for a verification run.

Only one instance can bind 4317, 8640, and 8641. If something else already owns them, stop and report that. Do not kill by process name, and do not `docker compose down` unless this run started Compose.

## Launch

From the repository root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
export USAGE_FILE="$PWD/.run/verify-usage.json"
./start.sh --detach
```

The dev virtualenv holds Playwright for Python. The drive uses the system Chrome channel (`channel="chrome"`) and does not download a second browser. `start.sh --detach` installs the Python virtualenvs for 8640 and 8641 when `fastapi` is missing, installs the frontend npm packages when `frontend/node_modules` is missing, starts tee-enclave-mock, blind-router, kb-vault, and Vite, and writes `.run/instance.env` plus the four pid files.

Ready means all three respond, not merely that a process exists:

- `curl -sf http://127.0.0.1:8641/health` returns `"service":"tee-enclave-mock"` and `"holdsPrivateKey":true`
- `curl -sf http://127.0.0.1:8640/health` returns `"holdsPrivateKey":false` and `"plaintextLogged":false`
- `curl -sf http://127.0.0.1:4317/` returns HTML containing `Privacy AI Blind Router`
- `.run/router.log` contains `Startup check passed: this process has no enclave private key`
- `curl -sf http://127.0.0.1:8642/health` returns the kb-vault service. Doctor also requires `VAULT_PID` and port `8642`.

The demo API key is `sk-demo-blind-router`. It is not shown on the workbench. No `LLM_API_KEY` is required. The enclave answers with the business-Chinese stub. Default seed is `privacy-ai-blind-router-demo-v1`; the workbench pins `trust/pinned-public.json`.

Teardown of processes this launch started is `./scripts/stop.sh` or the cleanup helper below. That does not delete evidence.

## Doctor

Run before driving, and whenever a page or request looks wrong:

```bash
.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh
```

Doctor is read-only. It checks that the PIDs in `.run/instance.env` are alive, that 4317 / 8640 / 8641 / 8642 belong to this run's recorded ports, that the router reports `holdsPrivateKey: false`, that the enclave and kb-vault health endpoints are up, that the workbench HTML contains `Privacy AI Blind Router`, and that `trust/pinned-public.json` exists. It exits non-zero when any check fails. Do not drive a stack doctor rejects. The knowledge-base drive is `./scripts/verify-kb-vault.sh`. Its browser round trip uses the mock enclave when no Chutes key is configured.

## Drive

Use Playwright against the real workbench. Stable handles are `data-testid` and the accessible names below. Do not click by coordinates. There is no tamper button on the workbench. Fail-closed is proven by altering the live attestation response before the page verifies it.

```bash
python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py
```

The helper covers the commercial path in one run:

1. Adapter fallback: `MOCK_MODE=true` does not call upstream; Phala and NEAR without credentials fall back to the stub; a dead attestation URL is `fallback`, not `fetched`.
2. The security badge is green and the question box is enabled. After the attestation public key is altered, the badge is red and the question box is disabled.
3. The vault is unlocked, `CANARY-FINANCE-5501` is uploaded to Finance, and Financial Sheet Lookup is sent. The canary is in the answer and absent from the router log and the POST body.
4. The auditor drawer shows a `0x` anchor hash and `Verified`. A flipped receipt hash is reported as a mismatch by `compareAnchor`.

Preconditions the helper assumes:

- Doctor would pass against `http://127.0.0.1:4317`
- `public/config.json` still sends `sk-demo-blind-router`
- No chain private key is required. The default anchor is simulated.

## Evidence

Write proof under `.cursor/skills/verify-privacy-blind-router/evidence/workbench/`. The drive helper creates that directory and writes:

- `idle.png` — two columns, scenario cards, green badge
- `fused.png` — red badge after the attestation public key is altered
- `answer.png` — bubbles, green badge, and the receipt mark only
- `drawer.png` — auditor drawer with plaintext, ciphertext, fingerprint, and tx hash
- `answer.aria.txt` and `drawer.aria.txt`
- `browser-network-request.json` — the exact POST body the browser sent
- `router-log-excerpt.txt` — ciphertext and anchor lines from `.run/router.log`
- `fallback.txt` — adapter and remote-attestation fallback results, with no secrets
- `summary.json` — pass flags for the shield, canary, and anchor

Also run the Chutes checks. They do not replace the demo drive and they do not light a green Chutes shield from a fixture:

```bash
python3 scripts/chutes_verify_test.py
python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_chutes_fuse.py
```

The unit test checks the documented `report_data` hash, the fail-closed gate, the ML-KEM request and response blobs, and that the router exits when it sees a refused key prefix without printing the value. The browser drive intercepts `/v1/channel` and `/v1/chutes/verify`. A matching quote with DCAP not run, an instance in `failed_instance_ids`, and a helper that claims `UpToDate` with a mismatched `report_data` must all stay on `Circuit breaker open` with the question box disabled and no chat POST. Evidence goes to `evidence/chutes-fuse/`. A live encrypted inference is not part of this drive. Do not invent a Chutes API key to make the capsule green.

Cleanup must not delete this directory or `evidence/chutes-fuse/`. Older evidence under `evidence/e2ee-chat/` is left in place.

## Cleanup

```bash
.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh
```

The helper runs `./scripts/stop.sh`, which signals only the PIDs recorded in `.run/instance.env` (process groups started by this launch). It removes those pid files. It does not delete `.cursor/skills/verify-privacy-blind-router/evidence/` or `verification-evidence/`. It does not `pkill`, `killall`, or match on `node` or `vite`.

If launch failed after starting processes, run cleanup before the next attempt so the ports are free.

## Helpers

- `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` — read-only readiness check. Invoke as `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` from the repo root.
- `.cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py` — Playwright drive of the commercial workbench. Invoke as `python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py` from the repo root.
- `.cursor/skills/verify-privacy-blind-router/scripts/drive_chutes_fuse.py` — Playwright drive of the Chutes fail-closed path. Invoke as `python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_chutes_fuse.py` from the repo root.
- `scripts/chutes_verify_test.py` — algorithm and router-refusal tests. Invoke as `python3 scripts/chutes_verify_test.py` from the repo root. The browser half imports `shared/protocol.js` inside Chrome.
- `.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh` — stop the recorded instance. Invoke as `.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh` from the repo root.

Feature map: `features/README.md`.
