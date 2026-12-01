# Privacy AI Blind Router

An employee asks a question in the browser. The browser retrieves passages from a local encrypted knowledge base, then encrypts the question and those passages before anything leaves the machine. The blind router checks the tenant, counts ciphertext bytes, and forwards the ciphertext. It cannot decrypt it.

The upstream in this build is `tee-enclave-mock` on port `8641`. With no model key it answers from a demo stub inside the mock enclave. `TEE_PROVIDER=chutes` is a separate channel: the browser encrypts to a verified Chutes instance key, and `8641` only forwards ciphertext. A failed attestation opens the circuit breaker. Chutes mode does not fall back to the demo enclave key.

`kb-vault` on port `8642` is the knowledge base. It boots locked, keeps the data key only in memory while unlocked, and stores documents in SQLCipher plus AES-256-GCM blobs. It never calls an embedding or model API.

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
        ▼
tee-enclave-mock :8641
  Mock channel: decrypt, answer, re-encrypt, sign a receipt.
  Chutes channel: verify evidence first, then forward ciphertext. Do not decrypt.
```

Hardware attestation does not pass through the blind router. In the demo channel the workbench fetches `/v1/attestation` and checks the pinned public key. If that check fails, the badge turns red and the question box stays disabled.

In the Chutes channel the browser generates a 64-character hex nonce and posts it to `8641 /v1/chutes/verify`. The adapter checks `confidential_compute === true`, then Intel TDX DCAP, TD debug, `report_data`, NVIDIA GPU attestation, and the RSA key-possession signature. The browser recomputes `report_data` from the quote bytes. The green badge stays off until every check passes. There is no fallback to the mock-v1 key while Chutes mode is on.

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

Open http://127.0.0.1:4317. Create the vault with a passphrase, unlock it, choose General, Legal, or Finance, and upload a PDF, DOCX, XLSX, or TXT file. A scanned PDF with no extractable text is rejected and is not indexed. Ask a question. The answer shows a source tag such as `acme-policy.pdf · p. 2`. `[Verified E2EE]` opens the audit drawer, including the chunk filename, location, `chunk_sha256`, and BM25 score that were encrypted for that turn.

While the vault is locked, a question is not sent and the browser does not search a local copy of the documents.

## Vault

`POST /vault/init` derives an Argon2id key from the passphrase, wraps a random 256-bit data key, and stores only the salt and the wrapped key in `data/vault/vault-meta.json`. It creates the SQLCipher database, seeds the General, Legal, and Finance workspaces, then locks before returning. `POST /vault/unlock` unwraps the key in memory. `POST /vault/lock` drops it and closes the database. Upload, list, and retrieve return `423 Locked` until the vault is unlocked.

Original files are AES-256-GCM blobs under `data/vault/blobs/`, named by id. Chunk text, filenames, and the BM25 source text live only inside the SQLCipher database. Retrieval tokenizes normalized English words and exact identifiers such as `CANARY-8841`. `ENABLE_LOCAL_EMBEDDINGS` defaults to false. Turning it on does not call a network; this build still ranks with BM25.

## Blind router

The router refuses to start if it sees `TEE_KEY_SEED`, `TEE_PRIVATE_KEY`, `LLM_API_KEY`, `PHALA_API_KEY`, `NEAR_AI_API_KEY`, `CHUTES_API_KEY`, `CHUTES_KEY`, `CHUTES_API_TOKEN`, `CHUTES_KEY_DIR`, or any environment value containing `cpk_`. It logs a ciphertext prefix only. The anchor ledger stores digests.

The demo tenant key `sk-demo-blind-router` is not a model key. The workbench reads it from `frontend/public/config.json` and does not show it.

## Chutes

Set `TEE_PROVIDER=chutes` only on `8641`. Put the key in `CHUTES_API_KEY` or in `CHUTES_KEY_DIR/api-key` (for example `/home/xhu70/chutes-key/api-key`). Do not commit that file. Do not put the key on `8640` or `8642`.

As of 2026-11-29 the catalog model `Qwen/Qwen3.8-27B-TEE` had `confidential_compute: true` and chute id `9ecb73cc-909b-5334-9cd8-74985945cff5`. Instance ids change. Do not pin them. A name that contains TEE is not enough; the catalog flag has to be true.

Intel DCAP and the NVIDIA GPU check run inside `8641` when `dcap-qvl`, `nv-attestation-sdk`, and `cryptography` are installed. If they are missing, or any check fails, the badge stays on the circuit breaker and the demo enclave key is not used.

`MOCK_MODE=true` does not turn the Chutes channel back into the demo enclave.

## Verify

```bash
./scripts/verify-kb-vault.sh
```

The script resets `data/vault`, starts the four local processes, and prints PASS or FAIL for lock enforcement, the on-disk byte scan, PDF / DOCX / XLSX retrieval, the scanned-PDF rejection, workspace isolation, and a browser round trip. The browser round trip uses the mock enclave when no Chutes key is configured. It does not claim a live Chutes inference.

`node scripts/chutes-verify.test.mjs` checks the Chutes decision gate, the ML-KEM request blob, and that the router exits when it sees a `cpk_` value without printing it.

Screenshots from the vault drive are written to `evidence/kb-vault/`.
