# Enterprise knowledge base

Employees ask questions about company documents. The documents live in a SQLCipher database on the user's machine. The passphrase that opens it never goes to a company server. Search runs locally. The question and the matching passages are sent to [Chutes](https://llm.chutes.ai/v1/chat/completions) with the user's own API key.

```mermaid
flowchart LR
  user[User holds the passphrase]
  vault[SQLCipher database on this machine]
  search[Local retrieval]
  chutes[Chutes API]
  user --> vault --> search --> chutes
```

| Who | What they can read |
| --- | --- |
| The user, and the vault process on their machine | Documents, the question, the passages, and the answer |
| The company running this product | Ciphertext only. There is no company server on the path |
| Chutes | The prompt: the question and the top passages. The model runs in their TEE |

Chutes' own API is an ordinary HTTPS chat-completions call. This project does not add a second encryption layer, a router, or an enclave of its own.

## Run

```bash
cp .env.example .env   # optional
./start.sh --detach
```

Open http://127.0.0.1:4317. Create the vault with a passphrase, unlock it, upload documents, paste your Chutes API key, and ask a question. The key is sent only to the local vault, which uses it for that call to Chutes and does not write it down.

The vault listens on `127.0.0.1:8642`. While it is locked it will not return document text.

Upload stores the encrypted original and returns. A worker in that process then parses the file, writes chunks, and builds the BM25 index. Embedding runs after the index. `GET /documents/{id}/status` reports the stage, how many chunks are done, and the error when a parse fails. `POST /documents/{id}/retry` runs that file again. Uploading the same filename replaces the previous chunks and vectors in one database transaction. Retrieval uses BM25 for a document until its vectors exist, and it ignores vectors from any other embedding version.

```bash
docker compose up --build
```

## Enterprise corpus

The loader knows [Wix/WixQA](https://huggingface.co/datasets/Wix/WixQA) (MIT, [arXiv:2505.08643](https://arxiv.org/abs/2505.08643)): 6,221 help-center articles. The download is gitignored. A 10-article sample is in `data/wixqa/sample_corpus.json`. Details and the other datasets that were considered are in [`DATASET.md`](DATASET.md).

```bash
python scripts/download_wixqa.py
# After the vault exists, upload articles through the local API
PYTHONPATH=kb-vault/src python scripts/load_wixqa.py --passphrase "your-passphrase" --limit 50
```

Retrieval is the existing BM25 ranker, plus local ONNX embeddings when `ENABLE_LOCAL_EMBEDDINGS=true` and the weights are on disk. The eval below was measured with embeddings off.

```bash
kb-vault/.venv/bin/python scripts/evaluate_wixqa.py --questions 200 --k 4
```

On all 6,221 articles (22,336 chunks) and the 200 expert-written questions, Recall@4 was **0.300** (60/200) and MRR was **0.205**. A hit means a gold article id is in the top 4 chunks. Those numbers are in `data/wixqa/eval_results.json`. BM25 scoring is unchanged, so the eval was not re-run.

## Tests

```bash
python3 -m venv kb-vault/.venv
kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt pytest
cd kb-vault
PYTHONPATH=src ENABLE_LOCAL_EMBEDDINGS=false .venv/bin/pytest tests/ -v
```

The Chutes call is mocked. One test checks that the outbound request goes to `llm.chutes.ai` and that the passphrase and the database key are not in it.

## Project origins

1. **[Personal-Knowledgebase](https://github.com/xhu703981/Personal-Knowledgebase)** (April to July 2026), kept under [`personal-knowledgebase/`](personal-knowledgebase/).
2. **[My-Mini-Wiki](https://github.com/xhu703981/My-Mini-Wiki)** (April to October 2026), kept under [`mini-wiki/`](mini-wiki/). It added hybrid retrieval.
3. **This repository.** The encrypted vault and the local ranker come from that work. Answering is a direct call to the Chutes API.

## License

MIT. Wix/WixQA is MIT, Wix.com AI Research, arXiv:2505.08643.
