# Blind Router verification map

This directory is the maintained source for verifying the commercial workbench of Privacy AI Blind Router. Read this index, then follow one feature file. The drive helper runs the shield, canary, and anchor path together. A pass of that helper does not by itself verify PDF retrieval.

## Baseline preconditions

- Launch with `./start.sh --detach` from the repo root after `npm install`.
- Set `USAGE_FILE=$PWD/.run/verify-usage.json` so the run does not write the demo's `data/usage.json`.
- Workbench: `http://127.0.0.1:4317`. Router: `http://127.0.0.1:8640`. Enclave: `http://127.0.0.1:8641`.
- Demo API key `sk-demo-blind-router` is sent from `frontend/public/config.json`. The workbench does not show a key field. Tenant name is `Acme`. The local knowledge base is kb-vault on port 8642. `./scripts/verify-kb-vault.sh` is the vault drive. Selectors that changed with the English workbench: `workspace-select`, `vault-status`, `vault-modal`, `vault-passphrase`, `vault-unlock`, `vault-lock`, `vault-upload`, `vault-doc`, `source-tag`, `chunk-provenance`, `chunk-sha`. Run `/maintain-verification-skill` when those move again.
- No model API key and no chain private key.
- Sample files: `samples/acme-travel-policy.txt` and `samples/acme-note.pdf`.
- Run `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` and require it to pass.
- Do not drive an instance this run did not start. Fixed ports mean a second instance cannot start beside the first.

## Driving conventions

- Start every recipe from a freshly loaded workbench unless that recipe says otherwise.
- Prefer `data-testid` and accessible names over coordinates.
- Browser actions go through Playwright (`channel: "chrome"`). Service checks go through `curl` against the router or enclave.
- The drive helper is `python3 .cursor/skills/verify-privacy-blind-router/scripts/drive_e2ee.py`. It covers the green/red badge, the canary, and the anchor drawer.
- Do not remove `.cursor/skills/verify-privacy-blind-router/evidence/` during cleanup.

## Proof and skip reporting

- Record the user action and the resulting state.
- UI proof includes a screenshot and an ARIA snapshot.
- Ciphertext proof includes the POST body and a copy of the router ciphertext log line.
- Report an unreached entry with the command that failed and the missing precondition. Do not mark it verified via a different path.

## Features

- [Green shield](./green-lock-attestation.md) — the capsule turns green only after the pinned trust root accepts the enclave report, and a tampered public key fuses the input.
- [E2EE chat](./e2ee-chat.md) — a question leaves the browser as Base64, the router log stays ciphertext, and the page shows the decrypted answer.
- [Local TXT/PDF retrieval](./local-rag.md) — uploaded files are chunked in the browser and only the hit snippet is sealed into the prompt.
- [Signed receipt and anchor](./signed-receipt.md) — the zero-retention receipt verifies before the answer is trusted, and the drawer shows the anchor hash.
- [Router tenant auth and usage](./router-tenant-auth.md) — the demo API key identifies the tenant. The workbench does not display the key. A bad key is rejected without a body log.
- [Chutes TEE](./chutes-tee.md) — a Chutes channel stays fused unless DCAP, GPU, RSA, and the browser's own report_data check all pass. The drive proves the fuse, not a live inference.
