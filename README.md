# Enterprise Knowledge Base with Privacy-Preserving AI Router

A production-ready enterprise knowledge base system with encrypted local retrieval and an optional privacy-blind AI router. Employees ask questions against company documentation (policies, HR guides, IT support, product docs) stored in an encrypted vault. The system retrieves relevant passages locally, then optionally routes queries through a privacy-preserving layer that cannot see the plaintext.

**Core Features:**
- **Encrypted Knowledge Vault** - SQLCipher + AES-256-GCM for documents and embeddings
- **Local Hybrid Retrieval** - BM25 + dense embeddings (ONNX on CPU), no cloud APIs
- **Privacy-Blind Router** - Ciphertext-only forwarding with tenant auth and rate limiting
- **End-to-End Encryption** - Browser-to-TEE with hardware attestation support
- **Enterprise Dataset** - Pre-integrated with Wix/WixQA (6,221 help articles, MIT license)

## Quick Start

```bash
# Download the Wix help-center corpus (needs the Hugging Face datasets library)
python scripts/download_wixqa.py

# Start the workbench, router, enclave, and vault
./start.sh --detach

# After the workbench has created the vault, upload articles (example: first 50)
PYTHONPATH=kb-vault/src python scripts/load_wixqa.py --passphrase "your-passphrase" --limit 50

# Open workbench at http://127.0.0.1:4317
# 1. Create vault with passphrase
# 2. Unlock and select workspace
# 3. Upload documents or use pre-loaded WixQA content
# 4. Ask questions - answers cite sources with verified E2EE
```

No API key required for the demo. The mock enclave encrypts the round trip without calling an upstream model.

## Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│ Workbench (TypeScript) :4317                                │
│ • Unlock encrypted vault                                    │
│ • Retrieve top-K chunks locally (BM25 + semantic)           │
│ • Encrypt question + passages with verified enclave key     │
│ • Display answer with source citations and audit drawer     │
└─────────────────────┬───────────────────────────────────────┘
                      │ ciphertext only
                      ▼
┌─────────────────────────────────────────────────────────────┐
│ Blind Router (Python) :8640                                 │
│ • Check tenant key (X-Tenant-Id)                            │
│ • Count ciphertext bytes (no decryption)                    │
│ • Rate limit per tenant (token bucket)                      │
│ • Anchor SHA-256 digest to ledger (no plaintext/ciphertext) │
│ • Forward body unchanged                                    │
└─────────────────────┬───────────────────────────────────────┘
                      │
                      ▼
┌─────────────────────────────────────────────────────────────┐
│ TEE Enclave (Python) :8641                                  │
│ Mock: Decrypt, answer from stub, re-encrypt, sign receipt   │
│ Chutes: Verify evidence, forward to Intel TDX + NVIDIA GPU  │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│ Knowledge Vault (Python) :8642                              │
│ • Boots locked, keeps DEK in memory only while unlocked     │
│ • SQLCipher database + AES-256-GCM blobs                    │
│ • Local embeddings (BAAI/bge-small-en-v1.5, ONNX, offline)  │
│ • Workspaces: General, Legal, Finance, or custom            │
│ • Supports PDF, DOCX, XLSX, CSV, TXT uploads                │
└─────────────────────────────────────────────────────────────┘
```

## Enterprise Knowledge Base

### Dataset: Wix/WixQA

The system ships with integration for **Wix/WixQA**, a real enterprise help center corpus:

- **6,221 articles** covering payments, domains, email, store operations, booking, CMS
- **MIT license** (commercial use permitted)
- **Q&A pairs** for retrieval evaluation (200 expert-written, 200 simulated, 6,221 synthetic)
- **Realistic PII** (masked names, emails, IDs) for privacy layer testing

See [`DATASET.md`](DATASET.md) for full details, alternatives considered, and evaluation results.

### Download and Load

```bash
# Download WixQA from HuggingFace (requires the datasets library)
python scripts/download_wixqa.py

# Optional: write the chunked JSON used for inspection. The file is gitignored.
PYTHONPATH=kb-vault/src python scripts/ingest_wixqa.py

# With the vault already initialized and running, upload articles through POST /documents
PYTHONPATH=kb-vault/src python scripts/load_wixqa.py --passphrase "your-passphrase" --limit 50
```

`scripts/load_wixqa.py` unlocks the vault, creates a workspace named Wix Help Center, and uploads each article as a text file. The vault parser chunks it and the existing BM25 index serves `POST /retrieve`. A committed 10-article sample lives at `data/wixqa/sample_corpus.json` so the ingestion tests do not need the full download.

### Custom Data

Upload your own documents via:
- **Workbench UI** - Drag-and-drop PDF, DOCX, XLSX, CSV, TXT
- **Vault API** - `POST /documents` with multipart/form-data
- **Ingestion script** - Adapt `scripts/ingest_wixqa.py` for your format

The vault chunks, indexes (BM25 + optional dense), and stores everything encrypted. While locked, retrieval is blocked and indexes are dropped from memory.

### Retrieval Evaluation

Measure Recall@k and MRR on the expert-written Q&A pairs:

```bash
kb-vault/.venv/bin/python scripts/evaluate_wixqa.py --questions 200 --k 4
```

Measured with `kb-vault/.venv/bin/python scripts/evaluate_wixqa.py` on this machine. Embeddings were off, so the ranker is the vault's BM25 path (`rank_chunks`, the same function `POST /retrieve` calls). The index was all 6,221 articles (22,336 chunks). The questions were the 200 expert-written pairs. A hit means a ground-truth article id appears in the top 4 chunks. MRR uses the rank of the first ground-truth article among the distinct articles in those chunks, and is 0 when the article is absent.

| Metric | Result |
| --- | --- |
| Recall@4 | 0.300 (60 / 200) |
| MRR | 0.205 |

The numbers are in `data/wixqa/eval_results.json`. The expert questions are paraphrased and often need more than one article, so lexical BM25 misses many of them. Turning on local embeddings uses the same hybrid ranker the vault already has; this run did not have the ONNX weights loaded.

## Privacy Router Layer

The blind router sits between the workbench and the enclave. It **cannot decrypt** the payload. Its design goals:

1. **Tenant authentication** - X-Tenant-Id header (demo key: `sk-demo-blind-router`)
2. **Rate limiting** - Token bucket per tenant (10/sec, burst 30 by default)
3. **Ciphertext-only logs** - Only a prefix is logged, no plaintext or full ciphertext
4. **Anchor ledger** - SHA-256 digest only, no plaintext or ciphertext bytes
5. **Key refusal** - Exits if it sees `TEE_PRIVATE_KEY`, `LLM_API_KEY`, etc.

The router health check **must** report `"holdsPrivateKey": false` and `"plaintextLogged": false`.

### Ports

| Service | URL | Role |
| --- | --- | --- |
| Workbench | http://127.0.0.1:4317 | Private chat, vault, hardware badge, audit drawer |
| Blind router | http://127.0.0.1:8640 | Tenant auth, rate limit, ciphertext forwarding |
| Enclave | http://127.0.0.1:8641 | Attestation, inference (mock or Chutes) |
| Knowledge vault | http://127.0.0.1:8642 | Encrypted storage, local retrieval |

## Encrypted Knowledge Vault

`kb-vault` on port `8642` stores documents and embeddings encrypted at rest. It boots locked and keeps the data encryption key (DEK) only in memory while unlocked.

### Vault Operations

```bash
# Initialize (creates Argon2id-wrapped key)
POST /vault/init
{ "passphrase": "your-secure-passphrase" }

# Unlock (unwraps DEK into memory)
POST /vault/unlock
{ "passphrase": "your-secure-passphrase" }

# Lock (zeroizes DEK, closes DB)
POST /vault/lock

# Upload document (PDF/DOCX/XLSX/CSV/TXT)
POST /documents
  workspace_id=<workspace-id>
  file=<multipart-upload>

# Retrieve chunks
POST /retrieve
{
  "workspace_id": "general",
  "query": "What is our refund policy?",
  "top_k": 4
}
```

The vault:
- **Refuses to start** if it sees `LLM_API_KEY`, `OPENAI_API_KEY`, or `CHUTES_API_KEY`
- **Encrypts files** as AES-256-GCM blobs under `data/vault/blobs/`
- **Encrypts index** in SQLCipher (chunk text, filenames, BM25 source, embeddings)
- **Drops BM25 index** from memory when locked
- **Reindexes embeddings** on unlock if `ENABLE_LOCAL_EMBEDDINGS=true` (default)

### Retrieval

With `ENABLE_LOCAL_EMBEDDINGS=true` (default), the vault:
1. Tokenizes query and chunk text (preserves `CANARY-8841`-style identifiers)
2. Ranks with BM25Okapi
3. Ranks with BAAI/bge-small-en-v1.5 (ONNX, CPU, offline)
4. Fuses by reciprocal rank (RRF, k=60)
5. Filters by `RETRIEVAL_MIN_COSINE` (default 0.50)
6. Applies character budget (1600 chars total)

With `ENABLE_LOCAL_EMBEDDINGS=false`, only BM25 is used (no cosine filter).

**Benchmark** (5000 chunks, Intel Xeon 4 CPUs):
- Cold query P50: 91.18 ms, P99: 440.74 ms
- Warm query P50: 83.62 ms, P99: 139.40 ms
- Index memory: ~273 MB

Run `kb-vault/.venv/bin/python scripts/bench_retrieval.py` to measure on your hardware.

## End-to-End Encryption

The workbench encrypts with the verified enclave or Chutes public key. The blind router sees only ciphertext.

### Mock Enclave (Default)

`TEE_PROVIDER=mock` (default). The workbench fetches `/v1/attestation` and checks a pinned public key. If the check fails, the badge turns red and the question box stays disabled.

The mock answers from a demo stub and signs a receipt. It does not call an upstream model unless you set `LLM_API_KEY` or `OPENAI_API_KEY` on port 8641 only (not on 8640 or 8642).

### Chutes (Intel TDX + NVIDIA GPU)

`TEE_PROVIDER=chutes` on port 8641 only. Put the key in `CHUTES_API_KEY` or `CHUTES_KEY_DIR/api-key`. Do not set it on 8640 or 8642.

The documented model is `google/gemma-4-31B-turbo-TEE` (chute `42ee92ba-a537-5a73-8741-876067750db7`, $0.12 in / $0.37 out per 1M tokens). It must have `confidential_compute: true` in the catalog.

The workbench generates a nonce, posts to `8641 /v1/chutes/verify`, and checks:
- Intel TDX DCAP quote (UpToDate, no advisories, debug bit off, `report_data` matches)
- NVIDIA GPU attestation (NRAS pass)
- RSA-PKCS1v15-SHA256 signature over `attested_body`

The green badge stays off until every check passes. There is no fallback to the mock key while Chutes mode is on.

```bash
# Docker with Chutes key mounted read-only into 8641 only
export CHUTES_KEY_DIR=/home/user/chutes-key
docker compose -f docker-compose.yml -f docker-compose.chutes.yml up --build

# Live end-to-end check (workbench → router → 8641 → Chutes)
export CHUTES_KEY_DIR=/home/user/chutes-key
./scripts/verify-chutes-live.sh

# Full check including vault retrieval
export CHUTES_KEY_DIR=/home/user/chutes-key
./scripts/verify-full-e2e-chutes.sh
```

## Run

```bash
# Local processes
cp .env.example .env   # optional
./start.sh --detach

# Docker Compose
docker compose up --build

# Stop local processes
./scripts/stop.sh
```

Open http://127.0.0.1:4317 and:
1. Create vault with passphrase (Argon2id key derivation)
2. Unlock vault
3. Select workspace (General, Legal, Finance, or create custom)
4. Upload documents or load WixQA dataset programmatically
5. Ask a question
6. View answer with source citations and `[Verified E2EE]` audit drawer

While the vault is locked, questions are not sent and the workbench does not search documents.

## Tests

```bash
# Set up Python environments
python3 -m venv kb-vault/.venv
kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt
kb-vault/.venv/bin/pip install pytest

python3 -m venv blind-router/.venv
blind-router/.venv/bin/pip install -r blind-router/requirements.txt

python3 -m venv tee-enclave-mock/.venv
tee-enclave-mock/.venv/bin/pip install -r tee-enclave-mock/requirements.txt

# Run vault tests. The WixQA cases use the committed sample and do not need the full download.
cd kb-vault
PYTHONPATH=src ENABLE_LOCAL_EMBEDDINGS=false .venv/bin/pytest tests/ -v

# Unit tests for key refusal, ciphertext-only logs, attestation fail-closed
python3 scripts/chutes_verify_test.py
python3 scripts/test_python_services.py

# Full system verification (vault, router, enclave, browser)
./scripts/verify-kb-vault.sh
```

The WixQA API test uploads the committed sample, retrieves a passage about event RSVP, seals that passage, and posts it through the blind router to the mock enclave. The decrypted answer quotes the passage. The router log does not contain the question.

## Project Origins

This enterprise knowledge base grew through three generations of prototypes. The privacy-preserving router is the layer on the encrypted vault.

1. **[Personal-Knowledgebase](https://github.com/xhu703981/Personal-Knowledgebase)** (April-July 2026) — The earliest prototype ([`personal-knowledgebase/`](personal-knowledgebase/)), exploring basic PDF text extraction for personal document processing.

2. **[My-Mini-Wiki](https://github.com/xhu703981/My-Mini-Wiki)** (April-October 2026) — Full-featured development ([`mini-wiki/`](mini-wiki/)) that added RAG-based retrieval with hybrid search (BM25 + dense embeddings), FastAPI endpoints, Docker containerization, and RAGAS evaluation.

3. **Privacy AI Blind Router** (this project) — Production system building on those foundations with encrypted storage (SQLCipher + AES-256-GCM), ciphertext-only routing, hardware attestation, and fail-closed TEE channels. The encrypted knowledge vault (`kb-vault`) and local hybrid retrieval directly descend from the Mini-Wiki architecture. The product is the enterprise knowledge base; the blind router carries a question and its retrieved passages as ciphertext.

## License

MIT (see [`LICENSE`](LICENSE))

**Dataset attribution:**
- Wix/WixQA: MIT License, Wix.com AI Research, arXiv:2505.08643

## Threat Model

See [`THREAT_MODEL.md`](THREAT_MODEL.md) for the router's security assumptions, out-of-scope attacks, and TEE attestation requirements.
