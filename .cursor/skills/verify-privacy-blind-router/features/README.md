# Blind Router verification map

This directory is the maintained source for verifying the employee workbench of Privacy AI Blind Router. Read this index, then follow one feature file. A pass of one feature does not verify the others.

## Baseline preconditions

- Launch with `./start.sh --detach` from the repo root after `npm install`.
- Set `USAGE_FILE=$PWD/.run/verify-usage.json` so the run does not write the demo's `data/usage.json`.
- Workbench: `http://127.0.0.1:4317`. Router: `http://127.0.0.1:8640`. Enclave: `http://127.0.0.1:8641`.
- Demo API key `sk-demo-blind-router`, tenant `演示企业`. No model API key.
- Sample files: `samples/acme-travel-policy.txt` and `samples/acme-note.pdf`.
- Run `.cursor/skills/verify-privacy-blind-router/scripts/doctor.sh` and require it to pass.
- Do not drive an instance this run did not start. Fixed ports mean a second instance cannot start beside the first.

## Driving conventions

- Start every recipe from a freshly loaded workbench unless that recipe says otherwise.
- Prefer `data-testid` and accessible names over coordinates.
- Browser actions go through Playwright (`channel: "chrome"`). Service checks go through `curl` against the router or enclave.
- The drive helper for the encrypted-chat feature is `node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs`. Other features are driven with the same Playwright session shape, using the selectors in their own file.
- Do not remove `.cursor/skills/verify-privacy-blind-router/evidence/` during cleanup.

## Proof and skip reporting

- Record the user action and the resulting state.
- UI proof includes a screenshot and an ARIA snapshot.
- Ciphertext proof includes the POST body and a copy of the router ciphertext log line.
- Report an unreached entry with the command that failed and the missing precondition. Do not mark it verified via a different path.

## Features

- [Green lock attestation](./green-lock-attestation.md) — the shield turns green only after the pinned trust root accepts the enclave report, and tamper drills fail closed.
- [E2EE chat](./e2ee-chat.md) — a question leaves the browser as Base64, the router log stays ciphertext, and the page shows the decrypted answer.
- [Local TXT/PDF retrieval](./local-rag.md) — uploaded files are chunked in the browser and only the hit snippet is sealed into the prompt.
- [Signed receipt](./signed-receipt.md) — the zero-retention receipt verifies before the answer is trusted.
- [Router tenant auth and usage](./router-tenant-auth.md) — the demo API key identifies the tenant, usage counts ciphertext bytes, and a bad key is rejected without a body log.
