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

## Latency

`scripts/bench.py` times three trees on one machine. A is `1aff386`: the upload response is sent after the chunks are committed. B is `1606175`: the upload response is sent after the encrypted original is stored, and a worker builds the index. D is this commit: the worker wakes when a job is queued, and up to 256 new documents are indexed in one transaction. Each row is the p50 or p95 of 5 runs after 1 warmup. The percentile is linear interpolation at rank `(n-1) * p`.

Measured on Linux 6.18.67+, Intel Xeon, 4 cores at 2400 MHz, MemTotal 16387680 kB, Python 3.12.3. Embeddings were off. `CHUTES_API_KEY` was unset, so Chutes end to end time and time to first token were not measured. That call runs only when the variable is set.

C is `7f99489`, the commit before the PR #4 merge. It was not timed. `store.py` and `ingest.py` match A, and `retrieve.py` differs by a comment. The old router and mock enclave need a browser seal plus two more processes. A vault-only run would repeat A.

Upload ack uses one article (2460 bytes) with a unique line each run, so a later run is not a duplicate blob. Time to searchable starts at the same request. On A it is the ack time. On B and D the clock stops when BM25 returns the token. B's worker waits up to 0.2s when it is idle, and that wait is inside B's number. Bulk ingest is all 6,221 articles into a fresh vault, 0 failures. Query time is `POST /retrieve` for the 200 expert questions on that index. The p50 and p95 use the 1,000 question times from 5 passes. The warmup pass builds the in-memory BM25 index. On A and B, later passes still read every chunk from SQLCipher. A profile of one warm query on the 22,336 chunks put 0.805s in `tokenize` (the cache was checked only after that), 0.044s in BM25 `get_scores`, and 0.050s in the overlap scan. The SQLCipher read of those rows was 0.20s. D checks the cache first and keeps the chunk rows in memory. Recall@4 and MRR are computed in process on the full corpus with embeddings off, same hit rule as `scripts/evaluate_wixqa.py`. All three scored 60/200 and MRR 0.204583, which is the value in `data/wixqa/eval_results.json` (shown as 0.205 at 3 decimals).

| Metric | A | B | D |
| --- | --- | --- | --- |
| Upload ack p50 (ms) | 2.5 | 2.6 | 2.1 |
| Upload ack p95 (ms) | 2.7 | 2.7 | 2.3 |
| Time to searchable p50 (ms) | 2.5 | 205.8 | 5.7 |
| Time to searchable p95 (ms) | 2.7 | 206.3 | 5.9 |
| Time to embedded | skipped | skipped | skipped |
| Bulk wall p50 (s) | 17.12 | 84.84 | 23.87 |
| Bulk wall p95 (s) | 17.26 | 85.49 | 23.95 |
| Bulk docs/min p50 | 21807.4 | 4399.7 | 15635.1 |
| Bulk docs/min p95 | 21875.0 | 4448.5 | 15843.3 |
| Query retrieval p50 (ms) | 1191.3 | 1215.8 | 120.6 |
| Query retrieval p95 (ms) | 1304.8 | 1318.8 | 195.6 |
| Chutes e2e p50 (ms) | not measured | not measured | not measured |
| Chutes TTFT p50 (ms) | not measured | not measured | not measured |
| Recall@4 | 0.300 | 0.300 | 0.300 |
| MRR | 0.205 | 0.205 | 0.205 |

Time to embedded was skipped. This machine has no `BAAI/bge-small-en-v1.5` ONNX file.

```bash
kb-vault/.venv/bin/python scripts/bench.py --versions D --runs 5
kb-vault/.venv/bin/python scripts/bench.py --report data/bench/latency_A.json data/bench/latency_B.json data/bench/latency_D.json
```

A and B are checked out in git worktrees. D is the current tree. The WixQA files stay under `data/wixqa/`. Raw samples are in `data/bench/latency_A.json`, `data/bench/latency_B.json`, and `data/bench/latency_D.json`.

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
