# E2EE chat

After the green capsule is on, the employee sends a question. The browser hybrid-encrypts it. The router request carries `messages` as Base64, and the page shows only the decrypted answer plus a small receipt mark.

## Sub-features

- `e2ee-ready` keeps Send disabled until the badge is verified and the question is non-empty.
- `e2ee-send` posts one `stream: false` body to `http://127.0.0.1:8640/v1/chat/completions`.
- `e2ee-ciphertext` keeps the question out of that body and out of the router log.
- `e2ee-decrypt` shows the answer on `[data-testid="assistant-text"]`. The default stub quotes a retrieved snippet and does not print an engineering banner.
- `e2ee-surface` keeps Base64, key hashes, attestation JSON, ports, and model tags off the conversation column.

## How to get to it (user POV)

- Open `http://127.0.0.1:4317/` and wait until the capsule reads `Hardware E2EE Verified`.
- Unlock the vault and upload a document if the question depends on one.
- Choose a scenario card, or type in the box named `Question` and choose the button named `Send`. Enter also sends; Shift+Enter inserts a newline.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- The badge is `data-state="verified"`.
- For the canary proof, unlock the vault and upload a Finance note containing `CANARY-FINANCE-5501`. The question itself does not contain that canary.

- **Ask from the scenario card.** Click `[data-testid="scenario-finance"]` (accessible name `Financial Sheet Lookup`). Select the Finance workspace first. Do not press Enter.
- **Read the answer.** Wait until `[data-testid="assistant-text"]` is visible. Its text contains `CANARY-FINANCE-5501` and does not contain `local stub`. `[data-testid="user-message"]` contains `finance reference`. `[data-testid="receipt-mark"]` is `data-state="verified"` and its text is `[Verified E2EE]`.
- **Read the wire.** The single `POST /v1/chat/completions` body has `stream` false and `messages` as a string. The raw body does not contain `CANARY-FINANCE-5501`.
- **Read the main column.** Before the drawer opens, `main` inner text does not contain `X25519`, `Base64`, `8640`, or `8641`.
- **Read the router.** `.run/router.log` contains `[BLIND-ROUTER][CIPHERTEXT-ONLY]` and the first 48 characters of `messages`, and does not contain `CANARY-FINANCE-5501`.
- **Proof.** Save `answer.png` and `answer.aria.txt` under `.cursor/skills/verify-privacy-blind-router/evidence/workbench/`. The helper `python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py` does this together with the shield and the anchor.

## Gotchas

- A green build or a 200 from `/health` does not prove encryption. The POST body and the router log have to be captured.
- Seeing `CANARY-FINANCE-5501` on screen is the decrypt check. Seeing it in the POST body or the router log is a failure.
- The ciphertext preview is not on the conversation. It is inside the auditor drawer, and only after the badge or the receipt mark is clicked.
- If the badge is `failed`, Send stays disabled. Reload the page instead of typing.
- Pressing Enter in the question box submits. The recipe clicks the scenario card so the keystroke is not part of the proof.
