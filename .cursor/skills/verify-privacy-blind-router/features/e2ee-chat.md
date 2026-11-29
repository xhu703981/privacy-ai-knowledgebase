# E2EE chat

After the green lock is on, the employee sends a question. The browser hybrid-encrypts it. The router request carries `messages` as Base64, and the page shows the decrypted answer plus a verified receipt.

## Sub-features

- `e2ee-ready` keeps Send disabled until the lock is verified and the question is non-empty.
- `e2ee-send` posts one `stream: false` body to `http://127.0.0.1:8640/v1/chat/completions`.
- `e2ee-ciphertext` keeps the question out of that body and out of the router log.
- `e2ee-decrypt` shows the stub answer, which echoes the question, on `[data-testid="assistant-text"]`.
- `e2ee-preview` shows the same ciphertext JSON in `[data-testid="request-preview"]`.

## How to get to it (user POV)

- Open `http://127.0.0.1:4317/` and wait until the shield reads `机密通道已建立`.
- Type in the box named `问题`.
- Choose the button named `发送`. Enter also sends; Shift+Enter inserts a newline.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- `[data-testid="api-key"]` is `sk-demo-blind-router`.
- The question box is empty. No file upload is required for this feature.

- **Confirm the channel.** Wait until `[data-testid="lock-status"]` is `data-state="verified"`. `[data-testid="send-button"]` is disabled while the question box is empty.
- **Ask.** Fill `[data-testid="chat-input"]` with `验证密文通道的口令是青岚-7741吗？`. Click `[data-testid="send-button"]`. Do not press Enter.
- **Read the answer.** Wait until `[data-testid="assistant-text"]` is visible. Its text contains `青岚-7741` and `本地存根`. `[data-testid="receipt"]` is `data-state="verified"`.
- **Read the wire.** The single `POST /v1/chat/completions` body has `stream` false and `messages` as a string. The raw body does not contain `青岚`. `[data-testid="request-preview"]` does not contain `青岚` either.
- **Read the router.** `.run/router.log` contains `[BLIND-ROUTER][CIPHERTEXT-ONLY]` and the first 48 characters of `messages`, and does not contain `青岚`.
- **Proof.** Save `e2ee-after.png`, `e2ee.aria.txt`, `browser-network-request.json`, `router-log-excerpt.txt`, and `summary.json` under `.cursor/skills/verify-privacy-blind-router/evidence/e2ee-chat/`. The helper `node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs` does this.

## Gotchas

- A green build or a 200 from `/health` does not prove encryption. The POST body and the router log have to be captured.
- The local stub repeats the question inside the decrypted answer. Seeing `青岚-7741` on screen is the decrypt check. Seeing it in the POST body is a failure.
- Pressing Enter in the question box submits. The recipe clicks `发送` so the keystroke is not part of the proof.
- If the lock is `failed` from a tamper drill, Send stays disabled. Reload the page instead of typing.
- This recipe does not upload a file. Retrieval is a separate feature.
