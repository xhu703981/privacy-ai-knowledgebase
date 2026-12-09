# Privacy AI Blind Router

An employee asks a question in the workbench. The workbench retrieves passages from a local encrypted knowledge base, then encrypts the question and those passages before anything leaves the machine. The blind router checks the tenant, counts ciphertext bytes, and forwards the ciphertext. It cannot decrypt the body.

## Project Origins

This privacy-aware blind router evolved through three generations of knowledge base prototypes:

1. **[Personal-Knowledgebase](https://github.com/xhu703981/Personal-Knowledgebase)** (April-July 2026) — The earliest prototype ([`personal-knowledgebase/`](personal-knowledgebase/)), exploring basic PDF text extraction for personal document processing.

2. **[My-Mini-Wiki](https://github.com/xhu703981/My-Mini-Wiki)** (April-October 2026) — Full-featured development ([`mini-wiki/`](mini-wiki/)) that added RAG-based retrieval with hybrid search (BM25 + dense embeddings), FastAPI endpoints, Docker containerization, and RAGAS evaluation.

3. **Privacy AI Blind Router** (this project) — Production system building on those foundations with encrypted storage (SQLCipher + AES-256-GCM), ciphertext-only routing, hardware attestation, and fail-closed TEE channels. The encrypted knowledge vault (`kb-vault`) and local hybrid retrieval directly descend from the Mini-Wiki architecture.

`8640` and `8641` are Python. The workbench on `4317` stays TypeScript because encryption runs in the browser. `8642` is Python. The upstream in this build is `tee-enclave-mock` on port `8641`. With no model key it answers from a demo stub inside the mock enclave. `TEE_PROVIDER=chutes` is a separate channel. The workbench encrypts to a verified Chutes instance key, and `8641` only forwards ciphertext. A failed attestation opens the circuit breaker. Chutes mode does not fall back to the demo enclave key.

`kb-vault` on port `8642` is the knowledge base. It boots locked. It keeps the data key only in memory while unlocked. It stores documents in SQLCipher plus AES-256-GCM blobs. It never calls an embedding or model API.

v1 is `stream: false` end to end.

## Architecture

```text
Workbench :4317
  Unlock the vault, pick a workspace, retrieve top-K passages from :8642
  Encrypt with the verified enclave or Chutes public key
          │  ciphertext only
          ▼
Blind router :8640
  Check the tenant key. Count ciphertext bytes.
  No private key. No decryption. Forward the body unchanged.
  Anchor a SHA-256 digest. The ledger has no plaintext and no ciphertext bytes.
          │
          ▼
tee-enclave-mock :8641
  Mock channel: decrypt, answer, re-encrypt, sign a receipt.
  Chutes channel: verify evidence first, then forward ciphertext. Do not decrypt.
```

Hardware attestation does not pass through the blind router. In the demo channel the workbench fetches `/v1/attestation` and checks the pinned public key. If that check fails, the badge turns red and the question box stays disabled.

In the Chutes channel the workbench generates a 64-character hex nonce and posts it to `8641 /v1/chutes/verify`. The adapter checks `confidential_compute === true`, then Intel TDX DCAP, the TD debug bit, `report_data`, NVIDIA GPU attestation, and the RSA key-possession signature. The workbench recomputes `report_data` from the quote bytes. The green badge stays off until every check passes. There is no fallback to the mock-v1 key while Chutes mode is on.

## Ports

| Service | URL | Role |
| --- | --- | --- |
| Workbench | http://127.0.0.1:4317 | Private chat, workspace, vault, hardware badge, audit drawer |
| Blind router | http://127.0.0.1:8640 | `POST /v1/chat/completions`, anchors, health |
| Enclave | http://127.0.0.1:8641 | Attestation, inference, or Chutes verify and invoke |
| Knowledge vault | http://127.0.0.1:8642 | Locked vault, workspaces, documents, local retrieval |

```bash
curl -s http://127.0.0.1:8640/health
curl -s http://127.0.0.1:8641/health
curl -s http://127.0.0.1:8642/health
```

The router health check must report `"holdsPrivateKey": false` and `"plaintextLogged": false`. The enclave reports `true` because the demo private key is allowed only there. The vault boots `"unlocked": false`.

## Run

```bash
cp .env.example .env   # optional
./start.sh --detach
```

No API key is required. The demo stub still encrypts the round trip. `./scripts/stop.sh` stops only the process IDs recorded in `.run/instance.env`.

```bash
docker compose up --build
```

Compose starts the workbench, the blind router, the mock enclave, and the vault. The router and the vault do not receive `LLM_API_KEY`, `OPENAI_API_KEY`, or `CHUTES_API_KEY`. The vault process exits if one of those is present in its own environment. `./start.sh` strips them from the vault and the router even when `.env` sets them for the enclave.

Open http://127.0.0.1:4317. Create the vault with a passphrase, unlock it, choose General, Legal, or Finance, and upload a PDF, DOCX, XLSX, or TXT file. A scanned PDF with no extractable text is rejected and is not indexed. Ask a question. The answer shows a source tag such as `acme-policy.pdf · p. 2`. `[Verified E2EE]` opens the audit drawer, including the retrieval mode, chunk filename, location, `chunk_sha256`, and the BM25, semantic, and fused scores that were encrypted for that turn.

While the vault is locked, a question is not sent and the workbench does not search a local copy of the documents.

## Vault

`POST /vault/init` derives an Argon2id key from the passphrase, wraps a random 256-bit data key, and stores only the salt and the wrapped key in `data/vault/vault-meta.json`. It creates the SQLCipher database, seeds the General, Legal, and Finance workspaces, then locks before returning. `POST /vault/unlock` unwraps the key in memory. `POST /vault/lock` drops it and closes the database. Upload, list, and retrieve return `423 Locked` until the vault is unlocked.

Original files are AES-256-GCM blobs under `data/vault/blobs/`, named by id. Chunk text, filenames, BM25 source text, and each chunk's normalized float32 embedding live only inside the SQLCipher database. There is no sidecar file of embeddings. Retrieval tokenizes normalized English words and exact identifiers such as `CANARY-8841`. With `ENABLE_LOCAL_EMBEDDINGS=true` (the default) the vault also ranks `BAAI/bge-small-en-v1.5` with ONNX on CPU and fuses the two lists by reciprocal rank, `1 / (60 + rank)`. The model is loaded from `/app/models` in the image, or from `kb-vault/models` under `./start.sh`, with `HF_HUB_OFFLINE=1`. `ENABLE_LOCAL_EMBEDDINGS=false` ranks with BM25 only. Neither mode calls an embedding API.

The BM25 index for one workspace stays in process memory. The process drops that workspace index when a document is added, deleted, or re-ingested. Locking the vault drops every index. A locked vault does not keep the decrypted index. The index is not written to disk.

`RETRIEVAL_MIN_COSINE` defaults to `0.50`. Hybrid retrieval drops a chunk whose dense cosine is below that value, including a chunk that BM25 ranked. BM25-only mode does not apply the cutoff. On `bge-small-en-v1.5` the question "What is our maximum financial payout exposure?" scores 0.5156 against the indemnification clause. The default is under that score. The Security & Audit drawer shows the threshold and the filtered chunk count. The chat column does not.

## Retrieval benchmark

Run this from the repository root after `kb-vault/.venv` exists and `kb-vault/models` contains the ONNX weights:

```bash
kb-vault/.venv/bin/python scripts/bench_retrieval.py
```

The script builds a temporary vault with 5000 synthetic chunks. It times 20 cold queries and 100 warm queries. A cold query drops the BM25 index first. A warm query reuses it. Each sample includes the SQLCipher read and the rank step. Percentiles use nearest rank, `ceil(p / 100 * n) - 1`. The 20 cold samples include the first query, which loads the ONNX weights.

Measured on an Intel Xeon processor with 4 CPUs and 16387320 KiB of RAM:

| Sample | P50 | P99 |
| --- | --- | --- |
| Cold, 20 queries | 91.18 ms | 440.74 ms |
| Warm, 100 queries | 83.62 ms | 139.40 ms |

RSS before the index was 90208 KiB. RSS after the first cold query was 363044 KiB. The index delta was 272836 KiB. Peak RSS was 370304 KiB.

## Blind router

The router refuses to start if it sees `TEE_KEY_SEED`, `TEE_PRIVATE_KEY`, `LLM_API_KEY`, `OPENAI_API_KEY`, `PHALA_API_KEY`, `NEAR_AI_API_KEY`, `CHUTES_API_KEY`, `CHUTES_KEY`, `CHUTES_API_TOKEN`, `CHUTES_KEY_DIR`, or any environment value containing `cpk_`. It logs a ciphertext prefix only. The anchor ledger stores digests.

The router keeps one token bucket per tenant in process memory. The bucket key is the `X-Tenant-Id` header when the value is 1 to 64 characters from `A-Z`, `a-z`, `0-9`, `.`, `_`, `:`, and `-`. Otherwise the key is the client IP. `ROUTER_RATE_PER_SEC` defaults to 10. `ROUTER_BURST` defaults to 30. A request past the limit gets HTTP 429, a `Retry-After` header, and `{"error":"rate_limited"}`. That request is not sent to 8641. Restarting the process drops the buckets. The table holds 4096 keys. A further new key shares one overflow bucket.

`GET /metrics` returns Prometheus text. The counters are `router_requests_total`, `router_rejected_total` with reason `rate_limited`, `plaintext_rejected`, `bad_json`, `payload_too_large`, or `upstream_error`, and `router_ciphertext_bytes_forwarded`. The text has counters only. It has no tenant id. It has no request body. It has no key.

The demo tenant key `sk-demo-blind-router` is not a model key. The workbench reads it from `frontend/public/config.json` and does not show it.

## Chutes

The default `TEE_PROVIDER` is `mock`. A Chutes launch is opt-in.

Set `TEE_PROVIDER=chutes` only on `8641`. Put the key in `CHUTES_API_KEY` or in `CHUTES_KEY_DIR/api-key` (for example `/home/xhu70/chutes-key/api-key`). Do not commit that file. Do not put the key on `8640` or `8642`.

The documented model for that channel is `google/gemma-4-31B-turbo-TEE`, chute id `42ee92ba-a537-5a73-8741-876067750db7`. It is the lowest-priced catalog model that has live end-to-end instances and `confidential_compute: true` ($0.12 in and $0.37 out per 1M tokens). Instance ids change. Do not pin them. A name that contains TEE is not enough. The catalog flag has to be true. If `CHUTES_CHUTE_ID` is set and it does not match the catalog, `8641` stops.

A live proof of this model returned Intel DCAP `UpToDate` with no advisories (`dcap-qvl` 0.7.1), the debug bit off, `report_data[:32]` equal to `SHA256(nonce + pubkey)`, an NVIDIA NRAS pass (`nv-attestation-sdk` 2.7.3), a verified RSA-PKCS1v15-SHA256 signature over `attested_body`, and one HTTP 200 on `/e2e/invoke`. The decrypted output was the canary. `kyber-py` 1.2.0 (`kyber_py.ml_kem.ML_KEM_768`) is the Python ML-KEM backend. `pqcrypto` 1.0.0 does not import. The NVIDIA SDK may print an end-of-support warning. That warning is not treated as a pass or a failure.

The `8641` image installs `dcap-qvl`, `nv-attestation-sdk`, `kyber-py`, and `cryptography`. If a check does not run, or any check fails, the badge stays on the circuit breaker and the demo enclave key is not used.

`MOCK_MODE=true` does not turn the Chutes channel back into the demo enclave.

Docker without a key:

```bash
docker compose up --build
```

Docker with the key mounted read-only into `8641` only:

```bash
export CHUTES_KEY_DIR=/home/xhu70/chutes-key
docker compose -f docker-compose.yml -f docker-compose.chutes.yml up --build
```

One live check through the workbench, the router, `8641`, and Chutes:

```bash
export CHUTES_KEY_DIR=/home/xhu70/chutes-key
./scripts/verify-chutes-live.sh
```

The four-service check also retrieves from the vault, then asks the live model for a canary and for a paraphrase of a clause that shares no keywords with the question:

```bash
export CHUTES_KEY_DIR=/home/xhu70/chutes-key
./scripts/verify-full-e2e-chutes.sh
```

Without that directory the script exits `FAIL key-present` before Docker starts. It does not print the key.

## Verify

```bash
./scripts/verify-kb-vault.sh
```

The script resets `data/vault`, starts the four local processes, and prints PASS or FAIL for lock enforcement, the on-disk byte scan, PDF / DOCX / XLSX retrieval, the scanned-PDF rejection, workspace isolation, and a browser round trip. The browser round trip uses the mock enclave when no Chutes key is configured. It does not claim a live Chutes inference.

`python3 scripts/chutes_verify_test.py` checks the Chutes decision gate, the ML-KEM request blob, and that the Python router exits when it sees a key with the refused prefix without printing it. `python3 scripts/test_python_services.py` checks key refusal, ciphertext-only logs, attestation fail-closed, nonce binding, the 409 retry, and a Chrome round trip that encrypts with `shared/protocol.js`. The service checks use `tee-enclave-mock/.venv` and `blind-router/.venv` when those interpreters exist. Create them with `python3 -m venv <service>/.venv && <service>/.venv/bin/pip install -r <service>/requirements.txt`. Browser drives use a separate dev environment: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`. They launch the system Chrome channel and do not download a second browser. A synthetic quote is not a DCAP pass. The test prints the status `dcap-qvl` actually returns.

Screenshots from the vault drive are written to `evidence/kb-vault/`.
