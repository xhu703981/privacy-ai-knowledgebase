# Chutes TEE channel

When `TEE_PROVIDER=chutes`, the workbench must not use the demo enclave key. The green shield lights only after catalog `confidential_compute`, a fresh nonce, Intel DCAP `UpToDate`, debug off, a browser-side `report_data` binding, NVIDIA GPU attestation, and RSA key possession all pass. Anything short of that fuses the input.

## Sub-features

- `chutes-channel` reads `GET /v1/channel`. A Chutes channel does not request `GET /v1/attestation`.
- `chutes-fuse-shape` keeps the red capsule when the quote binds but DCAP did not run, GPU did not run, or the RSA signature is absent.
- `chutes-fuse-failed-id` drops an instance that is listed in `failed_instance_ids` even if the other fields look complete.
- `chutes-fuse-binding` stays red when a helper reports DCAP `UpToDate` but the quote's `report_data` does not match the browser's own hash.
- `chutes-no-send` does not POST `/v1/chat/completions` while the capsule is red.

## How to get to it (user POV)

- The default `./start.sh` launch is the demo enclave, not Chutes. This path is reached by the workbench seeing `channel: "chutes"` from `8641`.
- The red capsule is `Circuit breaker open`. The question box and the scenario cards stay disabled.
- Open the capsule to read Intel TDX and NVIDIA status. That drawer must not say the demo stub or `mock-v1` is the Chutes result. `[data-testid="accepted-instance"]` shows the instance id `8641` accepted. The enclave log line is `accepted-instance <id>` and contains no key and no document text.
- A chat attests again immediately before encryption. `8641` fetches evidence first, then one `GET /e2e/instances` sample, attests until one instance passes, and binds that instance's invocation nonce for 30 seconds. Invoke uses that nonce and does not fetch discovery again. A 409 or an expired nonce starts over from discovery, at most 3 times. It never uses the demo enclave key. `[data-testid="chat-error"]` appears when the retries are exhausted. `[data-testid="chutes-turn"]` carries `data-attempts`, `data-served-instance`, `data-attest-ms`, and `data-invoke-ms`.

## Driving it with Playwright

Preconditions:

- Doctor passes against the demo stack. The drive intercepts `/v1/channel` and `/v1/chutes/verify`, so the server can stay on `TEE_PROVIDER=mock`.
- Do not invent a Chutes API key. This drive does not perform encrypted inference.

- **Shape-valid fuse.** Route `/v1/channel` to `chutes`. Route `/v1/chutes/verify` to one failed-list instance with a matching quote and one ordinary instance whose quote matches but `dcapRan` is false, `gpuRan` is false, and `rsa` is `absent`. Open the workbench. The badge `data-state` is `failed`, `data-channel` is `chutes`, and the question box is disabled. `/v1/attestation` is not requested.
- **Drawer.** Click the capsule. The claim says `Cryptographic attestation did not pass`. The text does not contain `GPU attestation passed`, `cryptographic attestation passed`, `mock-v1`, `Demo stub`, or the demo fingerprint. It does mention Intel TDX and NVIDIA. A helper `UpToDate` line is qualified with `did not accept` when `report_data` does not match.
- **Substituted key.** Reload with the same flags set to `UpToDate` / GPU pass / RSA pass, but the quote's `report_data` left empty. The badge stays `failed` and the drawer still does not claim a cryptographic pass.
- **No send.** No POST to `/v1/chat/completions` occurs. The canary is not introduced by this drive.

## Gotchas

- A fixture that only has the right JSON shape must not turn the capsule green. Green is not part of this drive.
- Absence of `signature` and `attested_body` is a failure, not a skip.
- `MOCK_MODE=true` does not switch `TEE_PROVIDER=chutes` back to the demo public key.
- The Chutes API key is not on the router. Do not put `cpk_` in the router environment to “make the drive pass.”
- `stream` stays false. This drive does not decrypt a model reply, because no live key is used.
- The documented Chutes model is `google/gemma-4-31B-turbo-TEE`. A live round trip is `./scripts/verify-chutes-live.sh` with `CHUTES_KEY_DIR` set to a directory that contains `api-key`. That script mounts the directory read-only into 8641 only. Do not mark it passed from this fuse drive, and do not invent a key.
