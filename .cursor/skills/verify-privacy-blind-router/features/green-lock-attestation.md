# Green lock attestation

The workbench fetches the enclave attestation on load and lights the green shield only after the signature, measurements, fingerprint, and report data match the pinned trust root. A tampered report or a wrong verifying key keeps chat disabled.

## Sub-features

- `lock-boot` shows `正在核验硬件证明` and a disabled question box until verification finishes.
- `lock-pass` shows `机密通道已建立` and enables the question box.
- `lock-inspect` opens the hardware fingerprint and X25519 public key.
- `lock-tamper` turns the shield red and disables chat when the report's encryption key is altered.
- `lock-wrong-pin` does the same when verification uses a verifying key that is not the pin.
- `lock-reverify` restores the green shield from a fresh attestation.

## How to get to it (user POV)

- Open `http://127.0.0.1:4317/`. The shield is the button named `查看硬件指纹与加密公钥`.
- Choose that button to open the dialog `硬件指纹与加密公钥`.
- Choose `演练篡改证明`, `演练错误信任根`, or `重新核验` inside the dialog.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- No earlier drill in this page load has left the lock failed. Reload the page if it has.

- **Wait for the green shield.** Open the workbench. Wait until `[data-testid="lock-status"]` has `data-state="verified"` and its text is `机密通道已建立`. `[data-testid="chat-input"]` is enabled.
- **Open the fingerprint.** Click `[data-testid="lock-button"]`. The dialog `[data-testid="attestation-dialog"]` shows `[data-testid="hardware-fingerprint"]` as 64 hex characters and `[data-testid="encryption-public-key"]` as the Base64 key from `trust/pinned-public.json` field `encryptionPublicKey`.
- **Tamper.** Click `[data-testid="drill-tamper"]` (accessible name `演练篡改证明`). `[data-testid="lock-status"]` becomes `data-state="failed"`. `[data-testid="lock-reason"]` contains `失败关闭`. `[data-testid="chat-input"]` is disabled and `[data-testid="send-button"]` is disabled.
- **Recover.** Click `[data-testid="reverify"]` (accessible name `重新核验`). The status returns to `data-state="verified"`.
- **Wrong trust root.** Click `[data-testid="drill-wrong-pin"]` (accessible name `演练错误信任根`). The status is `failed` again and the question box is disabled.
- **Proof.** Screenshot the failed dialog and record `lock-reason`. Reload, wait for `verified`, and screenshot the green shield. Both images stay in the evidence directory.

## Gotchas

- The shield is not green on first paint. Waiting only for the button to exist is not a pass.
- `重新核验` must run against the live enclave. Do not mark a pass from the in-memory report left behind by a drill.
- Changing `TEE_KEY_SEED` without regenerating `trust/pinned-public.json` fails closed the same way as the wrong-pin drill. That is the expected result, not a broken enclave.
- Closing the dialog does not undo a failed drill. Chat stays disabled until `重新核验` succeeds.
