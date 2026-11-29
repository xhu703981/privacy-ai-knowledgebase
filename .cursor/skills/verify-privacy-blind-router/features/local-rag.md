# Local TXT/PDF retrieval

The employee uploads a TXT or PDF. The browser splits it on blank lines and scores chunks locally. Only the winning snippet is sealed into the prompt. Other paragraphs never leave the page.

## Sub-features

- `rag-empty` explains that no private file is loaded.
- `rag-txt` chunks `samples/acme-travel-policy.txt` and lists the file.
- `rag-hit` puts the travel-code paragraph into the encrypted prompt and leaves the cafeteria paragraph out.
- `rag-pdf` chunks `samples/acme-note.pdf` and can return `PDF-TOKEN-5521` inside the decrypted answer only.

## How to get to it (user POV)

- Open the workbench and wait for `机密通道已建立`.
- Choose `上传 TXT / PDF`, which is the label on `[data-testid="file-input"]` (accessible name `上传知识文件`).
- Ask a question in the box named `问题` and choose `发送`.
- The user bubble shows `将写入密文的片段` when a chunk hit.

## Driving it with Playwright

Preconditions:

- Doctor passes.
- Reload so the knowledge list is empty (`[data-testid="kb-empty"]` is visible).
- The file input accepts `.txt` and `.pdf` only.

- **Upload the policy.** `setInputFiles` on `[data-testid="file-input"]` with `samples/acme-travel-policy.txt`. `[data-testid="kb-file"]` contains `acme-travel-policy.txt` and `5 段`.
- **Ask the code.** Fill `[data-testid="chat-input"]` with `差旅报销的特殊代号和审批人分别是什么？` and click `发送`.
- **See the hit.** `[data-testid="retrieved-snippet"]` contains `青岚-7741` and `林知夏`. `[data-testid="assistant-text"]` contains both. It does not contain `番茄牛腩`.
- **Confirm the wire.** The POST body and `[data-testid="request-preview"]` do not contain `青岚` or `番茄牛腩`.
- **PDF.** Reload, upload `samples/acme-note.pdf`, and ask `文档里的 PDF-TOKEN 是多少？`. `[data-testid="kb-file"]` contains `acme-note.pdf`. The assistant text contains `PDF-TOKEN-5521`. The POST body does not. The first PDF parse loads a worker and can take longer than a TXT upload.
- **Proof.** Screenshot the user bubble with the snippet and the ciphertext preview. Save the POST body next to it.

## Gotchas

- Retrieval is not “send the whole file”. `番茄牛腩` in the answer means the cafeteria chunk was sealed too, which fails this feature.
- Removing a file uses the button named `移除 acme-travel-policy.txt`. The list is in memory only; a reload clears it.
- A PDF that is only a scan, with no text layer, shows `[data-testid="kb-error"]` and adds no chunk. Do not treat that as a successful upload.
- Do not assert on the native “Choose files” control. The input is clipped off screen; the visible control is `上传 TXT / PDF`.
