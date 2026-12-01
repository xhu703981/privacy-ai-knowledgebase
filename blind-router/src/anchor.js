/**
 * 回执锚定。
 *
 * 只保存回执的 SHA-256。账本和链上数据都没有业务明文，也没有密文。
 * 没配链时生成带固定前缀算法的模拟交易哈希，同一回执永远得到同一个 0x 值。
 * 配了 CHAIN_RPC_URL 和 CHAIN_PRIVATE_KEY 才向 EVM 提交；失败就回退模拟，并标明不是上链。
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
      console.warn(`[BLIND-ROUTER][ANCHOR] 链上提交失败，改用本地模拟锚定。code=${error.code || "chain-error"}`);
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

/** 只哈希已经加密的请求和响应。账本不保存密文字节。 */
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
