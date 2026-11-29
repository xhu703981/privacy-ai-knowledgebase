# E2EE chat

After the green capsule is on, the employee sends a question. The browser hybrid-encrypts it. The router request carries `messages` as Base64, and the page shows only the decrypted answer plus a small receipt mark.

## Sub-features

- `e2ee-ready` keeps Send disabled until the badge is verified and the question is non-empty.
- `e2ee-send` posts one `stream: false` body to `http://127.0.0.1:8640/v1/chat/completions`.
- `e2ee-ciphertext` keeps the question out of that body and out of the router log.
- `e2ee-decrypt` shows the answer on `[data-testid="assistant-text"]`. The default stub quotes a retrieved snippet and does not print an engineering banner.
- `e2ee-surface` keeps Base64, key hashes, attestation JSON, ports, and model tags off the conversation column.

## How to get to it (user POV)

- Open `http://127.0.0.1:4317/` and wait until the capsule reads `硬件级端到端加密已开启`.
- Upload a knowledge file from 「企业知识库文档上传」 if the question depends on a document.
- Choose a scenario card, or type in the box named `问题` and choose the button named `发送`. Enter also sends; Shift+Enter inserts a newline.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- The badge is `data-state="verified"`.
- For the canary proof, upload `samples/acme-travel-policy.txt` first. The question itself does not contain `青岚`.

- **Ask from the scenario card.** Click `[data-testid="scenario-finance"]` (accessible name `财务制度问答`). Do not press Enter.
- **Read the answer.** Wait until `[data-testid="assistant-text"]` is visible. Its text contains `青岚-7741` and does not contain `番茄牛腩` or `本地存根`. `[data-testid="user-message"]` contains `差旅报销`. `[data-testid="receipt-mark"]` is `data-state="verified"` and its text is `[已通过防窃听验签]`.
- **Read the wire.** The single `POST /v1/chat/completions` body has `stream` false and `messages` as a string. The raw body does not contain `青岚`.
- **Read the main column.** Before the drawer opens, `main` inner text does not contain `X25519`, `Base64`, `8640`, or `8641`.
- **Read the router.** `.run/router.log` contains `[BLIND-ROUTER][CIPHERTEXT-ONLY]` and the first 48 characters of `messages`, and does not contain `青岚`.
- **Proof.** Save `answer.png` and `answer.aria.txt` under `.cursor/skills/verify-privacy-blind-router/evidence/workbench/`. The helper `node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs` does this together with the shield and the anchor.

## Gotchas

- A green build or a 200 from `/health` does not prove encryption. The POST body and the router log have to be captured.
- Seeing `青岚-7741` on screen is the decrypt check. Seeing it in the POST body or the router log is a failure.
- The ciphertext preview is not on the conversation. It is inside the auditor drawer, and only after the badge or the receipt mark is clicked.
- If the badge is `failed`, Send stays disabled. Reload the page instead of typing.
- Pressing Enter in the question box submits. The recipe clicks the scenario card so the keystroke is not part of the proof.
