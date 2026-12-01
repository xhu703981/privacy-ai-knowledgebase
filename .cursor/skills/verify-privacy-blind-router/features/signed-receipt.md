# Signed receipt and chain anchor

Each enclave response carries an Ed25519 zero-retention receipt. The workbench checks the signature against the pinned verifying key and checks that the prompt and completion hashes match what it encrypted and decrypted. A bad receipt hides the answer. After a good receipt, the router stores a SHA-256 of that receipt and the drawer shows the anchor.

## Sub-features

- `receipt-mark` renders `[Verified E2EE]` under the answer only when verification succeeded.
- `receipt-withhold` shows `[data-testid="answer-withheld"]` instead of the answer text when verification fails.
- `anchor-show` shows the tx hash, `Verified`, and the simulated-anchor label in the Security & Audit drawer.
- `anchor-mismatch` reports `mismatch` when the stored receipt hash is not the hash of the receipt the browser verified.

## How to get to it (user POV)

- Send a question after the green capsule is on, the same way as encrypted chat.
- Read `[Verified E2EE]` under the answer.
- Click that mark, or click the capsule, to open Security & Audit.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- The badge is `data-state="verified"`.
- No `CHAIN_PRIVATE_KEY` is set, so the anchor mode is simulated.

- **Verify the visible mark.** After the finance scenario send, `[data-testid="receipt-mark"]` is `data-state="verified"` and its text is `[Verified E2EE]`. The answer text is still visible.
- **Open the drawer.** Click `[data-testid="receipt-mark"]`. `[data-testid="auditor-drawer"]` is visible. `[data-testid="hardware-fingerprint"]` is 64 hex characters. `[data-testid="anchor-tx"]` matches `0x` plus 64 hex characters. `[data-testid="anchor-status"]` contains `Verified`. `[data-testid="anchor-mode"]` contains `simulated`. `[data-testid="inference-source"]` contains `Demo stub`. `[data-testid="chunk-sha"]` is the retrieved chunk hash.
- **Bind the anchor.** `GET /v1/anchors/:receiptId` with the demo bearer returns the same tx hash. `compareAnchor` from `shared/protocol.js` returns `verified` for that record and `mismatch` when `receiptSha256` is replaced with a different 64-hex string.
- **Read the ledger.** The anchor ledger file does not contain `CANARY-FINANCE-5501` and does not contain the ciphertext prefix.
- **Proof.** Save `drawer.png` and `drawer.aria.txt`. The router excerpt includes an `[ANCHOR]` line whose `tx=` matches the drawer.

## Gotchas

- The conversation does not print `zeroRetention: true`. Those flags stay inside the signed receipt. The mark is the employee-facing signal.
- The router does not check the receipt signature. A ciphertext log line is not receipt proof. The anchor line is proof that a hash was stored, not that the signature was checked.
- The default `0x` value is a simulated hash. `anchor-mode` must say it was not broadcast. Do not describe it as a Base Sepolia transaction unless `anchor-mode` says the EVM submit succeeded.
- There is no UI control that forges a receipt. Do not add one. The mismatch check is `compareAnchor` against a flipped hash.
- `answer-withheld` appearing on the happy-path question is a failure, not an alternate success.
