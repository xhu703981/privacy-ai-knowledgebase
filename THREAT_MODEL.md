# Threat model

This file names what each process can read. The bind address of port 8640 and its CORS policy stay as they are. Those choices are gaps, listed at the end.

## Assets

The question typed in the workbench, and the passages retrieved for it, are plaintext until the browser seals them.

The vault holds document bytes. It holds chunk text. It holds embeddings. At rest the database is SQLCipher and the original file is AES-256-GCM. While the vault is unlocked, that process has the plaintext in memory.

The mock enclave holds an X25519 private key and an Ed25519 private key derived from `TEE_KEY_SEED`.

Port 8641 holds the Chutes API key when `TEE_PROVIDER=chutes`.

The blind router holds the demo tenant key `sk-demo-blind-router`. That value identifies the caller. It is not a model key.

Receipts and the anchor ledger store digests. The default anchor hash is simulated.

## Actors

The employee uses the browser on port 4317.

The operator controls this machine. The operator controls the environment and the process accounts.

A network caller can open a TCP connection to whatever address a port publishes.

The Chutes instance is a remote process. This repository does not run it.

## Port 4317

The workbench is the browser. It sees the question and the passages because the employee typed the question and the vault returned the passages.

It seals the mock channel with X25519, HKDF-SHA256, and AES-256-GCM before `POST /v1/chat/completions`.

It seals the Chutes channel with ML-KEM-768, HKDF-SHA256, and ChaCha20-Poly1305 in `shared/chutes-e2ee.js` before that same POST.

It keeps the vault session token in page memory. It does not write that token to localStorage or sessionStorage.

It does not hold the enclave private key, the Chutes API key, or the vault passphrase after unlock. The passphrase is sent once to port 8642.

## Port 8640

The blind router listens on `0.0.0.0:8640`. `CORS_ORIGIN` defaults to `*`.

It checks the demo API key. It counts ciphertext bytes. It forwards the request body bytes to 8641.

It has no decrypt step. A ciphertext log line prints a prefix, a length, and a SHA-256. It refuses to start when the environment contains an enclave private key, a model key, or any value containing `cpk_`.

`POST /v1/chat/completions` spends one token from an in-memory bucket. The bucket key is the `X-Tenant-Id` header when the value is 1 to 64 characters from `A-Z`, `a-z`, `0-9`, `.`, `_`, `:`, and `-`. Otherwise the key is the client IP. Over the limit, the response is HTTP 429 with `Retry-After` and `{"error":"rate_limited"}`. Nothing is sent to 8641.

`GET /metrics` exposes counters only. The counters have no tenant id. They have no request body. They have no key.

The router can see ciphertext and request sizes. It can see the demo API key and the client IP. It can see a tenant header when the caller sends one. It cannot read the question or the passages from the ciphertext.

## Port 8641

8641 is inside the trust boundary. A compromised 8641 sees plaintext.

On the mock channel, 8641 holds the X25519 private key. It opens the browser envelope. It reads the question and the passages. It seals the answer back to the browser. The log records the plaintext length. The log does not record the text.

On the Chutes channel, `invoke_chutes_ciphertext` forwards the browser's ML-KEM envelope and does not open it. 8641 still fetches evidence and returns `dcapStatus`, `gpuOk`, and `rsa` to the browser. The browser recomputes `report_data` from the quote bytes. The browser does not verify the quote with Intel collateral, and it does not run the GPU check. A compromised 8641 can return a public key and a quote that agree with each other, and can set those status fields to pass. The browser then seals to that key. 8641 can open the seal.

8641 also holds the Chutes API key on that channel. The browser does not receive the discovery nonce. 8641 does.

`/v1/inference` returns 409 when Chutes mode is on. That handler does not open the user envelope.

## Port 8642

The vault binds to `127.0.0.1:8642`. CORS allows `http://127.0.0.1:4317` only.

While it is unlocked, it can read chunk text to answer a retrieval. It writes the BM25 index only in process memory. Locking the vault drops that index. The index is not written to disk.

It refuses to start when its environment contains a model key. It does not call an embedding API. The ONNX weights are read from disk.

A locked vault returns 423 and does not return chunk text.

## Chutes TEE

The attested Chutes instance can open the ML-KEM envelope, so it sees the question and the passages after a real invocation.

This repository does not contain a live quote or a live GPU report. Until one is committed, the workbench has no recorded evidence to check.

## Removing 8641 from the boundary

The next client runs in the browser as WASM. The browser would seal with ML-KEM-768, HKDF, and ChaCha20-Poly1305, and it would check DCAP and GPU evidence itself. After that, 8641 would not choose the peer key and would not see plaintext.

`shared/chutes-e2ee.js` already seals with ML-KEM-768, HKDF-SHA256, and ChaCha20-Poly1305. That file is JavaScript. It is not a WASM module.

These items block the move today.

The DCAP check uses `dcap-qvl` inside 8641. This repository has no WASM quote verifier and no collateral client in the browser.

The GPU check uses `nv-attestation-sdk` inside 8641. This repository has no browser client for that check.

Instance discovery and the Chutes API key stay on 8641. The browser does not hold the key.

The browser still trusts `dcapStatus`, `gpuOk`, and `rsa` from the 8641 response.

No live evidence file is committed, so the browser path cannot be checked against a recorded quote in this tree.

## Known gaps

Port 8640 binds `0.0.0.0`. Any interface on the host can open it.

`CORS_ORIGIN` on 8640 is `*`. A page on another origin can call it from a browser that already has the demo API key.

The token bucket is memory inside the 8640 process. A restart empties every bucket.

The default anchor is simulated. The hash is not an on-chain transaction. A chain submit runs only when `CHAIN_PRIVATE_KEY` matches a 32-byte hex key and `CHAIN_RPC_URL` is set.

No live DCAP or GPU evidence is committed. A green Chutes shield in this tree is not a recorded pass of a live quote.
