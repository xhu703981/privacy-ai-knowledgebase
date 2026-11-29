# Local TXT/PDF retrieval

The employee uploads a TXT or PDF. The browser splits it on blank lines and scores chunks locally. Only the winning snippet is sealed into the prompt. Other paragraphs never leave the page. The enclave does not keep a second plaintext copy of the file.

## Sub-features

- `rag-empty` shows `尚未上传` under 「企业知识库文档上传」.
- `rag-txt` lists `samples/acme-travel-policy.txt` after upload.
- `rag-hit` puts the travel-code paragraph into the encrypted prompt and leaves the cafeteria paragraph out.
- `rag-pdf` chunks `samples/acme-note.pdf` and can return `PDF-TOKEN-5521` inside the decrypted answer only.

## How to get to it (user POV)

- Open the workbench and wait for the green capsule.
- Choose 「企业知识库文档上传」, which labels `[data-testid="file-input"]` (accessible name `上传知识文件`).
- Choose 「财务制度问答」, or ask in the box named `问题`.
- The answer quotes the hit. The drawer’s 加密前 block shows the same paragraph. The conversation does not show a separate “snippet debug” card.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- Reload so the knowledge list shows `[data-testid="kb-empty"]`.
- The file input accepts `.txt` and `.pdf` only.

- **Upload the policy.** `setInputFiles` on `[data-testid="file-input"]` with `samples/acme-travel-policy.txt`. `[data-testid="kb-file"]` contains `acme-travel-policy.txt`.
- **Ask the code.** Click `[data-testid="scenario-finance"]`.
- **See the hit.** `[data-testid="assistant-text"]` contains `青岚-7741` and `林知夏`. It does not contain `番茄牛腩`.
- **See it in the drawer.** Click `[data-testid="receipt-mark"]`. `[data-testid="plaintext-compare"]` contains `青岚-7741`. `[data-testid="ciphertext-compare"]` does not.
- **Confirm the wire.** The POST body does not contain `青岚` or `番茄牛腩`.
- **PDF.** Reload, upload `samples/acme-note.pdf`, and ask `文档里的 PDF-TOKEN 是多少？`. `[data-testid="kb-file"]` contains `acme-note.pdf`. The assistant text contains `PDF-TOKEN-5521`. The POST body does not. The first PDF parse loads a worker and can take longer than a TXT upload. The combined drive helper does not run this PDF step.
- **Proof.** Screenshot the answer and the drawer. Save the POST body next to them.

## Gotchas

- Retrieval is not “send the whole file”. `番茄牛腩` in the answer means the cafeteria chunk was sealed too, which fails this feature.
- Removing a file uses the button named `移除 acme-travel-policy.txt`. The list is in memory only; a reload clears it.
- A PDF that is only a scan, with no text layer, shows `[data-testid="kb-error"]` and adds no chunk. Do not treat that as a successful upload.
- Do not assert on the native “Choose files” control. The input is clipped off screen; the visible control is `企业知识库文档上传`.
- The server must not be given a plaintext copy of the upload. The snippet is already inside the encrypted prompt.
