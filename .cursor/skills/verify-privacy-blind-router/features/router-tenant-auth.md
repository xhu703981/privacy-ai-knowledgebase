# Router tenant auth and usage

The workbench sends the enterprise API key to the blind router. A valid key resolves to tenant `演示企业` and increases the ciphertext byte counters. A wrong key is rejected. The router still does not log the question.

## Sub-features

- `auth-accept` shows `演示企业 · pilot` for the demo key.
- `auth-usage` increases `[data-testid="usage-requests"]` after a successful send and keeps `明文日志无`.
- `auth-reject` shows `[data-testid="auth-error"]` when the key is not the demo key.
- `auth-no-forward` leaves a rejected chat as `[data-testid="chat-error"]` and does not add an assistant answer.

## How to get to it (user POV)

- Read `企业租户` in the left column. The key field is named `企业 API Key`.
- The line under the key starts with `请求` and includes `明文日志无`.
- Replace the key and leave the field to see the tenant lookup refresh.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- `GET http://127.0.0.1:8640/v1/usage` with `Authorization: Bearer sk-demo-blind-router` returns `plaintextLogged: false`.
- `curl` the same path with `Authorization: Bearer not-a-real-key` returns HTTP 401. That request is not logged with a body.

- **See the tenant.** Load the workbench. `[data-testid="tenant-name"]` is `演示企业 · pilot`. `[data-testid="usage-requests"]` contains `明文日志无`.
- **Count a send.** Note the request count. Run the encrypted-chat send. The count increases by 1. `.run/router.log` gains a `[BLIND-ROUTER][CIPHERTEXT-ONLY]` line and does not contain the question.
- **Reject a bad key.** Fill `[data-testid="api-key"]` with `not-a-real-key`. `[data-testid="auth-error"]` contains `盲路由不接受这把企业 API Key`. Send `这句不该被转发`. `[data-testid="chat-error"]` contains `企业 API Key 无效`. No new `[data-testid="assistant-text"]` appears for that question. The router log does not contain `这句不该被转发`.
- **Proof.** Save the usage JSON from `GET /v1/usage` before and after the good send, plus the 401 response. Screenshot the tenant block with the error visible.

## Gotchas

- The usage file for a verification run is `.run/verify-usage.json` when Launch set `USAGE_FILE`. Do not assert against `data/usage.json` unless that is the file doctor’s environment is actually using.
- A 401 does not increment `requests`. Comparing counts across a rejected send should show no change.
- Restoring the demo key is required before the next feature. Fill `[data-testid="api-key"]` with `sk-demo-blind-router` and wait until `[data-testid="tenant-name"]` reads `演示企业 · pilot` again.
- The router refuses to boot if `LLM_API_KEY` or `TEE_KEY_SEED` is present in its environment. Doctor’s health check is the signal; do not export those variables to “help” the router.
