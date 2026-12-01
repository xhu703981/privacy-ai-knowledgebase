# Router tenant auth and usage

The workbench sends the enterprise API key from `frontend/public/config.json`. The key is not on the page. A valid key resolves to tenant `Acme` and increases the ciphertext byte counters. A wrong key is rejected. The router still does not log the question.

## Sub-features

- `auth-accept` answers `GET /v1/tenants/me` with `Acme` for the demo key.
- `auth-usage` increases `requests` after a successful send and keeps `plaintextLogged: false`.
- `auth-reject` returns HTTP 401 for a bearer that is not the demo key, and does not log a body.

## How to get to it (user POV)

- The employee does not see or edit an API key. Sending a question is enough for the demo tenant.
- An operator checks the tenant with curl, not with a field on the workbench.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- `GET http://127.0.0.1:8640/v1/usage` with `Authorization: Bearer sk-demo-blind-router` returns `plaintextLogged: false`.
- `curl` the same path with `Authorization: Bearer not-a-real-key` returns HTTP 401. That request is not logged with a body.

- **See the tenant.** `GET /v1/tenants/me` with the demo bearer returns `name` `Acme` and `plan` `pilot`.
- **Count a send.** Note `requests` from `GET /v1/usage`. Run the encrypted-chat send. The count increases by at least 1. `.run/router.log` gains a `[BLIND-ROUTER][CIPHERTEXT-ONLY]` line and does not contain the question.
- **Reject a bad key.** `GET /v1/usage` with `Authorization: Bearer not-a-real-key` returns 401. The router log does not contain `not-a-real-key` and does not contain a chat body for that call.
- **Proof.** Save the 401 status in `summary.json`. Do not look for `[data-testid="api-key"]`; that control is gone.

## Gotchas

- The usage file for a verification run is `.run/verify-usage.json` when Launch set `USAGE_FILE`. Do not assert against `data/usage.json` unless that is the file doctor’s environment is actually using.
- A 401 does not increment `requests`.
- The router refuses to boot if `LLM_API_KEY` or `TEE_KEY_SEED` is present in its environment. Doctor’s health check is the signal; do not export those variables to “help” the router.
- `CHAIN_PRIVATE_KEY` may be present on the router when an operator opts into the EVM adapter. It is not a decryption key. The default verification run leaves it empty.
