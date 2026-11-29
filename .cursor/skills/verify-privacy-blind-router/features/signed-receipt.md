# Signed receipt

Each enclave response carries an Ed25519 zero-retention receipt. The workbench checks the signature against the pinned verifying key and checks that the prompt and completion hashes match what it encrypted and decrypted. A bad receipt hides the answer.

## Sub-features

- `receipt-show` renders the receipt id and the zero-retention flags under the answer.
- `receipt-bind` rejects a receipt whose prompt hash is not the hash of this request.
- `receipt-withhold` shows `[data-testid="answer-withheld"]` instead of the answer text when verification fails.

## How to get to it (user POV)

- Send any question after the green lock is on, the same way as encrypted chat.
- Read the block under the answer titled `零留存回执已验证`.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- The lock is `data-state="verified"`.
- `e2ee-chat` is the path that produces a receipt. Run that send first, or repeat its question.

- **Verify the visible receipt.** After Send, `[data-testid="receipt"]` is `data-state="verified"`. Its text contains `zeroRetention: true`, `plaintextPersisted: false`, and `stream: false`. `[data-testid="receipt-id"]` is a non-empty id.
- **Bind it to this call.** The receipt in the JSON response verifies with `trust/pinned-public.json`. `promptSha256` equals the SHA-256 of the canonical plaintext that was sealed, and `completionSha256` equals the SHA-256 of `[data-testid="assistant-text"]` only after the local stub's full text is what was decrypted. Compare hashes in code with `shared/protocol.js` `verifyReceipt`; do not reimplement signing.
- **Proof.** Screenshot the receipt block. Save the response receipt object beside the screenshot. The answer text must still be visible, which is what `data-state="verified"` allows.

## Gotchas

- The router does not check the receipt. A log line on the router is not receipt proof.
- The stub answer is longer than the user's question. Hash the decrypted `content` string, not the on-screen heading.
- There is no UI control that forges a receipt. Do not add one. Signature failure is covered by `verifyReceipt` against a flipped signature in a Node check; the page path for this feature is the honest success path.
- `answer-withheld` appearing on the happy-path question is a failure, not an alternate success.
