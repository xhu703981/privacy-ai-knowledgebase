"""Receipt anchoring.

Only the SHA-256 of a receipt is stored. The ledger and the chain hold no business plaintext and no ciphertext.
Without a chain, a simulated transaction hash is derived from a fixed prefix. The same receipt always yields the same 0x value.
CHAIN_RPC_URL and CHAIN_PRIVATE_KEY are both required before an EVM submission. A failed submission falls back to the simulation and says so.
"""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import datetime, timezone
from pathlib import Path

LEDGER = Path(os.environ.get("ANCHOR_LEDGER") or Path.cwd() / "data" / "anchor-ledger.json")

SIMULATED_NOTE = "simulated local anchor, not broadcast to a chain"
EVM_RECEIPT_NOTE = "Submitted to the configured EVM network. The chain stores only the receipt digest."
FALLBACK_NOTE = "Chain submission failed. Fell back to a simulated local anchor."
SIMULATED_FORWARD_NOTE = (
    "Ciphertext digest only. The ciphertext and the plaintext were not stored. simulated local anchor, not broadcast to a chain"
)
EVM_FORWARD_NOTE = "Submitted to the configured EVM network. The chain stores only the ciphertext digest."


def js_iso(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def canonical_json(value) -> str:
    """Match shared/protocol.js canonicalJson. Key order is sorted. Undefined keys are omitted."""
    if value is None or not isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    # None is JSON null and is kept. A missing key is already absent from the dict.
    keys = sorted(value.keys())
    parts = [json.dumps(key, ensure_ascii=False) + ":" + canonical_json(value[key]) for key in keys]
    return "{" + ",".join(parts) + "}"


def simulated_tx_hash(receipt_sha256: str) -> str:
    digest = sha256_hex(f"pabr-sim-anchor-v1:{receipt_sha256}")
    return f"0x{digest}"


def receipt_digest(receipt: dict) -> str:
    return sha256_hex(canonical_json({"body": receipt["body"], "signature": receipt["signature"]}))


def chutes_forward_record(fields: dict) -> dict:
    return {
        "type": "chutes-ciphertext-forward-v1",
        "forwardId": fields["forwardId"],
        "requestSha256": fields["requestSha256"],
        "responseSha256": fields["responseSha256"],
        "instanceId": fields["instanceId"],
        "chuteId": fields["chuteId"],
    }


def chutes_forward_digest(record: dict) -> str:
    return sha256_hex(canonical_json(record))


def _load_ledger() -> dict:
    try:
        parsed = json.loads(LEDGER.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"anchors": {}}
    if not isinstance(parsed, dict) or not isinstance(parsed.get("anchors"), dict):
        return {"anchors": {}}
    return parsed


def _save_ledger(store: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")


def chain_configured() -> bool:
    key = str(os.environ.get("CHAIN_PRIVATE_KEY") or "").strip()
    if len(key) != 66 or not key.startswith("0x"):
        return False
    try:
        int(key[2:], 16)
    except ValueError:
        return False
    return bool(os.environ.get("CHAIN_RPC_URL"))


def _submit_evm(receipt_sha256: str) -> str:
    from web3 import Web3

    provider = Web3.HTTPProvider(os.environ["CHAIN_RPC_URL"], request_kwargs={"timeout": 12})
    web3 = Web3(provider)
    account = web3.eth.account.from_key(os.environ["CHAIN_PRIVATE_KEY"].strip())
    transaction = {
        "from": account.address,
        "to": account.address,
        "value": 0,
        "data": bytes.fromhex(receipt_sha256),
        "nonce": web3.eth.get_transaction_count(account.address),
        "chainId": web3.eth.chain_id,
    }
    transaction["gas"] = web3.eth.estimate_gas(transaction)
    if hasattr(web3.eth, "gas_price"):
        transaction["gasPrice"] = web3.eth.gas_price
    signed = account.sign_transaction(transaction)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    sent = web3.eth.send_raw_transaction(raw)
    text = sent.hex()
    return text if text.startswith("0x") else f"0x{text}"


def _place_anchor(receipt_id: str, receipt_sha256: str, notes: dict) -> dict:
    mode = "simulated"
    tx_hash = simulated_tx_hash(receipt_sha256)
    chain = "local-simulated"
    note = notes["simulated"]
    if chain_configured():
        try:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                tx_hash = pool.submit(_submit_evm, receipt_sha256).result(timeout=12)
            except FuturesTimeout as exc:
                timeout = RuntimeError("timeout")
                timeout.code = "CHAIN_TIMEOUT"
                raise timeout from exc
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            mode = "evm"
            chain = os.environ.get("CHAIN_NAME") or "evm"
            note = notes["evm"]
        except Exception as exc:
            code = getattr(exc, "code", None) or "chain-error"
            print(
                f"[BLIND-ROUTER][ANCHOR] Chain submission failed. Using a simulated local anchor. code={code}",
                flush=True,
            )
            mode = "simulated-fallback"
            tx_hash = simulated_tx_hash(receipt_sha256)
            chain = "local-simulated"
            note = notes["fallback"]
    record = {
        "receiptId": receipt_id,
        "receiptSha256": receipt_sha256,
        "txHash": tx_hash,
        "mode": mode,
        "chain": chain,
        "note": note,
        "anchoredAt": js_iso(),
    }
    store = _load_ledger()
    store["anchors"][record["receiptId"]] = record
    _save_ledger(store)
    print(
        f"[BLIND-ROUTER][ANCHOR] receipt={record['receiptId']} sha256={receipt_sha256} mode={mode} tx={tx_hash} "
        "The ledger records the digest only. No plaintext and no ciphertext.",
        flush=True,
    )
    return record


def anchor_receipt(receipt: dict) -> dict:
    body = receipt.get("body") if isinstance(receipt, dict) else None
    if not isinstance(body, dict) or not body.get("receiptId") or not isinstance(receipt.get("signature"), str):
        raise ValueError("receipt-missing")
    digest = receipt_digest(receipt)
    return _place_anchor(
        body["receiptId"],
        digest,
        {"simulated": SIMULATED_NOTE, "evm": EVM_RECEIPT_NOTE, "fallback": FALLBACK_NOTE},
    )


def anchor_ciphertext_forward(fields: dict) -> dict:
    request_sha = sha256_hex(fields["requestCiphertext"])
    response_sha = sha256_hex(fields["responseCiphertext"])
    digest = chutes_forward_digest(
        chutes_forward_record(
            {
                "forwardId": fields["forwardId"],
                "requestSha256": request_sha,
                "responseSha256": response_sha,
                "instanceId": fields["instanceId"],
                "chuteId": fields["chuteId"],
            }
        )
    )
    return _place_anchor(
        fields["forwardId"],
        digest,
        {"simulated": SIMULATED_FORWARD_NOTE, "evm": EVM_FORWARD_NOTE, "fallback": FALLBACK_NOTE},
    )


def get_anchor(receipt_id: str):
    return _load_ledger()["anchors"].get(receipt_id)


def anchor_mode_label() -> str:
    return "evm-configured" if chain_configured() else "simulated"
