# Green shield attestation

The workbench fetches the enclave attestation on load and lights the capsule only after the signature, measurements, fingerprint, and report data match the pinned trust root. A tampered report keeps chat disabled.

## Sub-features

- `badge-boot` shows `Checking security environment` and a disabled question box until verification finishes.
- `badge-pass` shows `Hardware E2EE Verified` and enables the question box.
- `badge-fuse` turns the capsule to `Circuit breaker open` and disables the question box when `encryptionPublicKey` in the attestation response is altered.
- `badge-recover` restores the green capsule after a reload that receives the unaltered attestation.

## How to get to it (user POV)

- Open `http://127.0.0.1:4317/`. The capsule is the button `[data-testid="security-badge"]` at the top right of the conversation.
- There is no tamper control on the page. A failed proof is what the employee sees if the report does not match the built-in trust root.
- Click the capsule to open the auditor drawer. That does not change the badge state.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- Do not intercept `/v1/attestation` on the first load.

- **Wait for the green capsule.** Open the workbench. Wait until `[data-testid="security-badge"]` has `data-state="verified"` and its text contains `Hardware E2EE Verified`. `[data-testid="chat-input"]` is enabled. `[data-testid="scenario-finance"]` is enabled.
- **Tamper the live report.** `page.route` `**/v1/attestation`, flip the first character of `encryptionPublicKey`, then reload. Wait until the badge `data-state` is `failed` and the text contains `Circuit breaker open`. `[data-testid="chat-input"]` is disabled. `[data-testid="send-button"]` is disabled. `[data-testid="scenario-finance"]` is disabled.
- **Recover.** `page.unroute` that pattern and reload. The badge returns to `data-state="verified"` and the question box is enabled.
- **Proof.** Screenshot the green idle workbench before the route, and the red capsule after the reload. Both images stay in the evidence directory.

## Gotchas

- The capsule is not green on first paint. Waiting only for the button to exist is not a pass.
- Do not add a tamper button back onto the workbench. The fuse is the real verifier rejecting a modified attestation.
- Changing `TEE_KEY_SEED` without regenerating `trust/pinned-public.json` fails closed the same way. That is the expected result, not a broken enclave.
- Opening the auditor drawer does not undo a failed verification. Chat stays disabled until a later load receives a report the pin accepts.
- A remote attestation field on the report does not replace `quote.format`. The format stays `mock-v1`. Flipping that format fails closed.
- `TEE_PROVIDER=chutes` does not use this pinned key. Do not “repair” a Chutes fuse by falling back to `/v1/attestation`. That path is covered by `chutes-tee.md`.
