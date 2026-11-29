---
name: verify-privacy-blind-router
description: Drive the Privacy AI Blind Router employee workbench at http://127.0.0.1:4317 and prove the blind router only sees ciphertext. Use when changing the chat UI, green-lock attestation, local TXT/PDF retrieval, signed receipt, tenant auth, or the router/TEE passthrough.
---

# Verify Privacy AI Blind Router

The primary surface is the employee workbench, a Vite React app. The blind router (`:8640`) and tee-enclave-mock (`:8641`) are the services it calls. This skill launches the local Node stack from `./start.sh`, not Docker Compose. Compose uses the same ports; do not start it for a verification run.

Only one instance can bind 4317, 8640, and 8641. If something else already owns them, stop and report that. Do not kill by process name, and do not `docker compose down` unless this run started Compose.

## Launch

From the repository root:

```bash
npm install
export USAGE_FILE="$PWD/.run/verify-usage.json"
./start.sh --detach
```

`npm install` pulls Playwright, which the drive uses with the system Chrome channel (`channel: "chrome"`). `start.sh --detach` installs service dependencies if `node_modules` is missing, starts tee-enclave-mock, blind-router, and Vite, and writes `.run/instance.env` plus `.run/tee.pid`, `.run/router.pid`, `.run/frontend.pid`.

Ready means all three respond, not merely that a process exists:

- `curl -sf http://127.0.0.1:8641/health` returns `"service":"tee-enclave-mock"` and `"holdsPrivateKey":true`
- `curl -sf http://127.0.0.1:8640/health` returns `"holdsPrivateKey":false` and `"plaintextLogged":false`
- `curl -sf http://127.0.0.1:4317/` returns HTML containing `盲路由工作台`
- `.run/router.log` contains `启动自检通过：本进程没有飞地私钥`

The demo API key is `sk-demo-blind-router`. No `LLM_API_KEY` is required. The enclave answers with the labeled local stub. Default seed is `privacy-ai-blind-router-demo-v1`; the workbench pins `trust/pinned-public.json`.

Teardown of processes this launch started is `./scripts/stop.sh` or the cleanup helper below. That does not delete evidence.

## Doctor

Run before driving, and whenever a page or request looks wrong:

```bash
.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh
```

Doctor is read-only. It checks that the PIDs in `.run/instance.env` are alive, that 4317 / 8640 / 8641 belong to this run's recorded ports, that the router reports `holdsPrivateKey: false`, that the enclave health endpoint is up, that the workbench HTML contains `盲路由工作台`, and that `trust/pinned-public.json` exists. It exits non-zero when any check fails. Do not drive a stack doctor rejects.

## Drive

Use Playwright against the real workbench. Stable handles are `data-testid` and the accessible names below. Do not click by coordinates.

```bash
node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs
```

That helper drives the mapped feature `e2ee-chat` only. Other features in `features/` have their own steps; do not claim them verified because this one passed.

Preconditions the helper assumes:

- Doctor would pass against `http://127.0.0.1:4317`
- The API key field still has the default `sk-demo-blind-router`
- No knowledge file is required for `e2ee-chat`

The helper opens the workbench, waits until `[data-testid="lock-status"]` is `data-state="verified"`, types `验证密文通道的口令是青岚-7741吗？` into `[data-testid="chat-input"]`, clicks `[data-testid="send-button"]` (accessible name `发送`), and waits for `[data-testid="assistant-text"]`.

It fails the run if any of these are false:

- the assistant text contains `青岚-7741` and `本地存根`
- `[data-testid="receipt"]` is `data-state="verified"`
- the captured `POST http://127.0.0.1:8640/v1/chat/completions` body has `stream: false`, `messages` as a string, and does not contain `青岚`
- `.run/router.log` contains `[BLIND-ROUTER][CIPHERTEXT-ONLY]` and the ciphertext prefix, and does not contain `青岚`

## Evidence

Write proof under `.cursor/skills/verify-privacy-blind-router/evidence/e2ee-chat/`. The drive helper creates that directory and writes:

- `e2ee-after.png` — workbench after the decrypted answer and the ciphertext preview are on screen
- `e2ee.aria.txt` — Playwright ARIA snapshot of `main` after the answer
- `browser-network-request.json` — the exact POST body the browser sent
- `router-log-excerpt.txt` — ciphertext log lines copied from `.run/router.log`
- `summary.json` — pass flags for the canary, receipt state, and ciphertext prefix

Capture the action and the result: the network body is the action leaving the browser, the assistant text plus receipt state are the result, and the router log is the side effect. The local stub is the production default when `LLM_API_KEY` is unset; it is not a test-only endpoint. Do not point the workbench at a fake router.

Cleanup must not delete this directory.

## Cleanup

```bash
.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh
```

The helper runs `./scripts/stop.sh`, which signals only the PIDs recorded in `.run/instance.env` (process groups started by this launch). It removes those pid files. It does not delete `.cursor/skills/verify-privacy-blind-router/evidence/` or `verification-evidence/`. It does not `pkill`, `killall`, or match on `node` or `vite`.

If launch failed after starting processes, run cleanup before the next attempt so the ports are free.

## Helpers

- `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` — read-only readiness check. Invoke as `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` from the repo root.
- `.cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs` — Playwright drive of `e2ee-chat`. Invoke as `node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs` from the repo root.
- `.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh` — stop the recorded instance. Invoke as `.cursor/skills/verify-privacy-blind-router/scripts/cleanup.sh` from the repo root.

Feature map: `features/README.md`.
