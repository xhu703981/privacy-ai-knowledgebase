# Local retrieval through kb-vault

The workbench asks `kb-vault` on port 8642 for the top passages in the active workspace. The browser encrypts those passages with the question. It does not keep a second plaintext index, and it does not fall back to browser-side chunking while the vault is locked.

## Sub-features

- `vault-locked` shows `Vault Locked` and `Manage docs`. Upload and retrieve return 423 until unlock.
- `vault-upload` accepts PDF, DOCX, XLSX, CSV, TXT, and MD inside the vault modal.
- `rag-hit` puts the matching passage into the encrypted prompt and shows a source tag such as `acme-policy.pdf · p. 2`.
- `scanned-pdf` rejects a PDF with no extractable text and does not store an empty chunk.

## How to get to it (user POV)

- Open the workbench and wait for `Hardware E2EE Verified`.
- Open Manage docs, create or unlock the vault, choose a workspace, and upload a file.
- Choose a scenario card, or ask in the box named `Question`.
- The answer quotes the hit and shows a source tag. Security & Audit lists the chunk hash. The conversation does not show a separate snippet-debug card.

## Driving it with Playwright

Preconditions:

- Doctor passes, including port 8642.
- The vault passphrase for this drive is `vault-demo-passphrase`.
- `./scripts/verify-kb-vault.sh` is the full empirical drive: lock, byte scan, formats, scanned PDF, workspace isolation, and the browser round trip.

- **Unlock.** Click `[data-testid="vault-status"]`. Fill `[data-testid="vault-passphrase"]`. Click `[data-testid="vault-init"]` on a new vault, then `[data-testid="vault-unlock"]`.
- **Upload.** Select the workspace, then `setInputFiles` on `[data-testid="vault-upload"]`. `[data-testid="vault-doc"]` lists the file and its chunk count.
- **Ask.** Click `[data-testid="scenario-finance"]` or `[data-testid="scenario-policy"]` after selecting the matching workspace.
- **See the hit.** `[data-testid="assistant-text"]` contains the canary. `[data-testid="source-tag"]` names the file and location.
- **See it in the drawer.** Click `[data-testid="receipt-mark"]`. `[data-testid="plaintext-compare"]` contains the canary. `[data-testid="ciphertext-compare"]` does not. `[data-testid="retrieval-mode"]` says `Hybrid: BM25 + Local ONNX` when local embeddings are on, or `BM25 only` when they are off. `[data-testid="chunk-provenance"]` lists filename, location, `chunk_sha256`, and the BM25, semantic, and fused scores.
- **Confirm the wire.** The POST body does not contain the canary.
- **Proof.** Screenshot the idle workbench, the vault modal, the answer, the drawer, and the fused badge.

## Gotchas

- A locked vault must not search documents in the browser. The question stays on the page and nothing is posted to 8640.
- After unlock, the workbench keeps the vault session token in memory and sends `Authorization: Bearer` on retrieve, documents, workspaces, and lock. It is not stored in localStorage or sessionStorage, and it is not put in the query string. Lock clears it. `/health` stays public and returns only `ok`, `service`, `unlocked`, and `initialized`.
- A scanned PDF returns `scanned_pdf_unsupported` and adds no document.
- `CANARY-FINANCE-5501` uploaded to Finance must return no hits when the query workspace is Legal.
- Deleting a document uses the button inside `[data-testid="vault-doc"]`. The file is removed from the encrypted database and the blob directory.
- Do not assert on the native file dialog. The visible control is `Upload PDF, DOCX, XLSX, or TXT`.
