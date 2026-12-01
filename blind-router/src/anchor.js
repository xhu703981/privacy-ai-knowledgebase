/**
 * Receipt anchoring.
 *
 * Only the SHA-256 of a receipt is stored. The ledger and the chain hold no business plaintext and no ciphertext.
 * Without a chain, a simulated transaction hash is derived from a fixed prefix. The same receipt always yields the same 0x value.
 * CHAIN_RPC_URL and CHAIN_PRIVATE_KEY are both required before an EVM submission. A failed submission falls back to the simulation and says so.
 */
import fs from "node:fs";
import path from "node:path";
import { receiptDigest, sha256Hex, simulatedTxHash } from "../../shared/protocol.js";
import { chutesForwardDigest, chutesForwardRecord } from "../../shared/chutes-bind.js";

const LEDGER = process.env.ANCHOR_LEDGER || path.join(process.cwd(), "data", "anchor-ledger.json");

function loadLedger() {
  try {
    const parsed = JSON.parse(fs.readFileSync(LEDGER, "utf8"));
    if (!parsed || typeof parsed !== "object" || !parsed.anchors) return { anchors: {} };
    return parsed;
  } catch {
    return { anchors: {} };
  }
}

function saveLedger(store) {
  fs.mkdirSync(path.dirname(LEDGER), { recursive: true });
  fs.writeFileSync(LEDGER, `${JSON.stringify(store, null, 2)}\n`);
}

function chainConfigured() {
  return /^0x[0-9a-fA-F]{64}$/.test(String(process.env.CHAIN_PRIVATE_KEY || "").trim()) && Boolean(process.env.CHAIN_RPC_URL);
}

async function submitEvm(receiptSha256) {
  const { Wallet, JsonRpcProvider } = await import("ethers");
  const provider = new JsonRpcProvider(process.env.CHAIN_RPC_URL);
  const wallet = new Wallet(process.env.CHAIN_PRIVATE_KEY.trim(), provider);
  const pending = await wallet.sendTransaction({
    to: wallet.address,
    value: 0n,
    data: `0x${receiptSha256}`,
  });
  return pending.hash;
}

function withTimeout(promise, ms) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(Object.assign(new Error("timeout"), { code: "CHAIN_TIMEOUT" })), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

async function placeAnchor(receiptId, receiptSha256, notes) {
  let mode = "simulated";
  let txHash = await simulatedTxHash(receiptSha256);
  let chain = "local-simulated";
  let note = notes.simulated;

  if (chainConfigured()) {
    try {
      txHash = await withTimeout(submitEvm(receiptSha256), 12000);
      mode = "evm";
      chain = process.env.CHAIN_NAME || "evm";
      note = notes.evm;
    } catch (error) {
      console.warn(`[BLIND-ROUTER][ANCHOR] Chain submission failed. Using a simulated local anchor. code=${error.code || "chain-error"}`);
      mode = "simulated-fallback";
      txHash = await simulatedTxHash(receiptSha256);
      chain = "local-simulated";
      note = notes.fallback;
    }
  }

  const record = {
    receiptId,
    receiptSha256,
    txHash,
    mode,
    chain,
    note,
    anchoredAt: new Date().toISOString(),
  };
  const store = loadLedger();
  store.anchors[record.receiptId] = record;
  saveLedger(store);
  console.log(
    `[BLIND-ROUTER][ANCHOR] receipt=${record.receiptId} sha256=${receiptSha256} mode=${mode} tx=${txHash} The ledger records the digest only. No plaintext and no ciphertext.`,
  );
  return record;
}

export async function anchorReceipt(receipt) {
  if (!receipt?.body?.receiptId || typeof receipt.signature !== "string") {
    throw new Error("receipt-missing");
  }
  const receiptSha256 = await receiptDigest(receipt);
  return placeAnchor(receipt.body.receiptId, receiptSha256, {
    simulated: "simulated local anchor, not broadcast to a chain",
    evm: "Submitted to the configured EVM network. The chain stores only the receipt digest.",
    fallback: "Chain submission failed. Fell back to a simulated local anchor.",
  });
}

/** Hash the already-encrypted request and response. The ledger does not store ciphertext bytes. */
export async function anchorCiphertextForward(fields) {
  const requestSha256 = await sha256Hex(fields.requestCiphertext);
  const responseSha256 = await sha256Hex(fields.responseCiphertext);
  const digest = await chutesForwardDigest(
    chutesForwardRecord({
      forwardId: fields.forwardId,
      requestSha256,
      responseSha256,
      instanceId: fields.instanceId,
      chuteId: fields.chuteId,
    }),
  );
  return placeAnchor(fields.forwardId, digest, {
    simulated: "Ciphertext digest only. The ciphertext and the plaintext were not stored. simulated local anchor, not broadcast to a chain",
    evm: "Submitted to the configured EVM network. The chain stores only the ciphertext digest.",
    fallback: "Chain submission failed. Fell back to a simulated local anchor.",
  });
}

export function getAnchor(receiptId) {
  return loadLedger().anchors[receiptId] || null;
}

export function anchorModeLabel() {
  return chainConfigured() ? "evm-configured" : "simulated";
}
