/**
 * 端到端证明：
 *   - 证明签名可验证，篡改或错误信任根会失败关闭
 *   - 发往盲路由的 messages 是 Base64，正文不在请求体、不在路由日志、不在飞地日志
 *   - 浏览器（以及本脚本里的同一套 Web Crypto）能解出带标签的回答并验过回执
 *   - 工作台绿锁、失败关闭、上传 TXT、检索片段、解密后的回答都在页面上
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import {
  b64ToBytes,
  generateEphemeral,
  openSeal,
  payloadBytes,
  REQUEST_INFO,
  RESPONSE_INFO,
  seal,
  sha256Hex,
  verifyAttestation,
  verifyReceipt,
  compareAnchor,
} from "../shared/protocol.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const router = process.env.ROUTER_URL || "http://127.0.0.1:8640";
const tee = process.env.TEE_URL || "http://127.0.0.1:8641";
const web = process.env.WEB_URL || "http://127.0.0.1:4317";
const apiKey = process.env.DEMO_API_KEY || "sk-demo-blind-router";
const evidence = path.join(root, "verification-evidence", "prove");
const canary = "青岚-7741";
const approver = "林知夏";
const distractor = "番茄牛腩";

fs.mkdirSync(evidence, { recursive: true });

function fail(message) {
  console.error(`FAIL ${message}`);
  process.exitCode = 1;
  throw new Error(message);
}

function assert(condition, message) {
  if (!condition) fail(message);
  console.log(`ok  ${message}`);
}

const pin = JSON.parse(fs.readFileSync(path.join(root, "trust", "pinned-public.json"), "utf8"));
const report = await (await fetch(`${tee}/v1/attestation`)).json();
const verdict = await verifyAttestation(report, pin);
assert(verdict.ok === true, "真实证明通过钉扎信任根");

const tampered = { ...report, encryptionPublicKey: `A${String(report.encryptionPublicKey).slice(1)}` };
const tamperedVerdict = await verifyAttestation(tampered, pin);
assert(tamperedVerdict.ok === false, `篡改加密公钥失败关闭：${tamperedVerdict.reason}`);

const wrongPin = { ...pin, verifyingKey: `A${pin.verifyingKey.slice(1)}` };
const wrongPinVerdict = await verifyAttestation(report, wrongPin);
assert(wrongPinVerdict.ok === false, `错误信任根失败关闭：${wrongPinVerdict.reason}`);

const routerHealth = await (await fetch(`${router}/health`)).json();
assert(routerHealth.holdsPrivateKey === false, "盲路由健康检查声明不持有私钥");

const plaintextRejected = await fetch(`${router}/v1/chat/completions`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` },
  body: JSON.stringify({
    stream: false,
    model: "deepseek-chat",
    messages: [{ role: "user", content: canary }],
  }),
});
assert(plaintextRejected.status === 400, "明文 messages 数组被拒绝");

const unauthorized = await fetch(`${router}/v1/usage`, {
  headers: { Authorization: "Bearer not-a-real-key" },
});
assert(unauthorized.status === 401, "错误 API Key 返回 401");

const inner = {
  model: "deepseek-chat",
  messages: [
    {
      role: "system",
      content: `你是企业机密助手。\n\n【片段1｜制度｜相关度 1.00】\n特殊代号：${canary}。审批人是${approver}。`,
    },
    { role: "user", content: "差旅报销的特殊代号和审批人分别是什么？" },
  ],
};
const ephemeral = await generateEphemeral();
const sealed = await seal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(verdict.publicKey),
  payload: inner,
  aadBytes: ephemeral.publicRaw,
  infoLabel: REQUEST_INFO,
});
const requestBody = {
  stream: false,
  model: "deepseek-chat",
  ephemeralPublicKey: ephemeral.publicB64,
  nonce: sealed.nonce,
  messages: sealed.ciphertext,
};
const raw = JSON.stringify(requestBody);
assert(!raw.includes(canary) && !raw.includes(approver), "协议请求体不含代号或审批人");
assert(typeof requestBody.messages === "string" && requestBody.stream === false, "messages 是密文字符串且 stream 为 false");

const response = await fetch(`${router}/v1/chat/completions`, {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    Authorization: `Bearer ${apiKey}`,
    "X-Request-Id": "prove-http",
  },
  body: raw,
});
const data = await response.json();
assert(response.ok, `盲路由转发成功 ${response.status} ${data.error || ""}`);
const opened = await openSeal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(verdict.publicKey),
  nonceB64: data.nonce,
  ciphertextB64: data.ciphertext,
  aadBytes: ephemeral.publicRaw,
  infoLabel: RESPONSE_INFO,
});
assert(opened.stub === true && opened.calledUpstream === false, "默认路径是演示存根，未调用外部模型");
assert(!opened.content.includes("本地存根"), "回答不带工程标签");
assert(opened.content.includes(canary) && opened.content.includes(approver), "飞地解密后看得到片段，客户端也能解开");
assert(!JSON.stringify({ nonce: data.nonce, ciphertext: data.ciphertext }).includes(canary), "响应密文栏不含代号原文");

const receipt = await verifyReceipt(data.receipt, pin, {
  promptSha256: await sha256Hex(payloadBytes(inner)),
  completionSha256: await sha256Hex(new TextEncoder().encode(opened.content)),
});
assert(receipt.ok === true, "零留存回执签名、提问摘要、回答摘要都通过");
const anchorTx = response.headers.get("x-anchor-tx");
assert(anchorTx && /^0x[0-9a-f]{64}$/.test(anchorTx), "响应头带有锚定交易哈希");
const anchorRecord = await (
  await fetch(`${router}/v1/anchors/${data.receipt.body.receiptId}`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  })
).json();
assert((await compareAnchor(data.receipt, anchorRecord)) === "verified", "回执摘要与锚定一致");
const flippedAnchor = { ...anchorRecord, receiptSha256: "ab".repeat(32) };
assert((await compareAnchor(data.receipt, flippedAnchor)) === "mismatch", "改过的摘要会被判定为不一致");

const routerLog = fs.readFileSync(path.join(root, ".run", "router.log"), "utf8");
const teeLog = fs.readFileSync(path.join(root, ".run", "tee.log"), "utf8");
assert(routerLog.includes("[BLIND-ROUTER][CIPHERTEXT-ONLY]"), "路由日志有密文演示行");
assert(!routerLog.includes(canary) && !routerLog.includes(approver), "路由日志没有代号或审批人");
assert(!teeLog.includes(canary) && !teeLog.includes(approver), "飞地日志没有代号或审批人");
assert(routerLog.includes(requestBody.messages.slice(0, 48)), "路由日志打出了本次密文头部");

const usage = await (await fetch(`${router}/v1/usage`, { headers: { Authorization: `Bearer ${apiKey}` } })).json();
assert(usage.requests >= 1 && usage.plaintextLogged === false, `用量已计数且声明无明文日志 requests=${usage.requests}`);

fs.writeFileSync(path.join(evidence, "router-request.json"), `${JSON.stringify(requestBody, null, 2)}\n`);
fs.writeFileSync(
  path.join(evidence, "router-log-excerpt.txt"),
  routerLog
    .split("\n")
    .filter((line) => line.includes("CIPHERTEXT-ONLY") || line.includes("盲路由"))
    .join("\n") + "\n",
);

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const networkBodies = [];
page.on("request", (request) => {
  if (request.method() === "POST" && request.url().includes("/v1/chat/completions")) {
    networkBodies.push(request.postData() || "");
  }
});

await page.goto(web);
await page.waitForFunction(
  () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "verified",
  null,
  { timeout: 15000 },
);
await page.screenshot({ path: path.join(evidence, "01-green-lock.png") });

await page.route("**/v1/attestation", async (route) => {
  const upstream = await route.fetch();
  const json = await upstream.json();
  const key = String(json.encryptionPublicKey || "");
  json.encryptionPublicKey = `${key.startsWith("A") ? "B" : "A"}${key.slice(1)}`;
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(json) });
});
await page.reload();
await page.waitForFunction(
  () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "failed",
);
const tamperReason = await page.getByTestId("security-badge").innerText();
assert(tamperReason.includes("Circuit breaker open"), `页面篡改后熔断：${tamperReason}`);
assert(await page.getByTestId("chat-input").isDisabled(), "篡改后输入框禁用");
await page.screenshot({ path: path.join(evidence, "02-tampered-attestation.png") });
await page.unroute("**/v1/attestation");
await page.reload();
await page.waitForFunction(
  () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "verified",
);
const wrongReason = wrongPinVerdict.reason;

const uiCanary = "CANARY-FINANCE-5501";
const uiFixture = path.join(evidence, "finance-note.txt");
fs.writeFileSync(uiFixture, "Finance reference code CANARY-FINANCE-5501 is recorded for the Q4 close.\n");
await page.getByTestId("vault-status").click();
await page.getByTestId("vault-modal").waitFor();
if (await page.getByTestId("vault-init").count()) {
  await page.getByTestId("vault-passphrase").fill("vault-demo-passphrase");
  await page.getByTestId("vault-init").click();
  await page.getByTestId("vault-unlock").waitFor({ timeout: 15000 });
}
if (await page.getByTestId("vault-unlock").count()) {
  await page.getByTestId("vault-passphrase").fill("vault-demo-passphrase");
  await page.getByTestId("vault-unlock").click();
}
await page.getByTestId("vault-lock").waitFor({ timeout: 15000 });
await page.getByRole("button", { name: "Close vault" }).click();
await page.getByTestId("workspace-select").selectOption("finance");
await page.waitForFunction(() => document.querySelector("#workspace-select")?.value === "finance");
await page.getByTestId("vault-status").click();
await page.getByTestId("vault-upload").setInputFiles(uiFixture);
await page.locator('[data-testid="vault-doc"]').first().waitFor({ timeout: 15000 });
await page.getByRole("button", { name: "Close vault" }).click();
await page.getByTestId("chat-input").fill("Which finance reference code is recorded?");
await page.getByTestId("send-button").click();
await page.getByTestId("assistant-text").waitFor({ timeout: 20000 });

const answer = await page.getByTestId("assistant-text").innerText();
const receiptState = await page.getByTestId("receipt-mark").getAttribute("data-state");
await page.screenshot({ path: path.join(evidence, "03-decrypted-answer.png") });
await page.getByTestId("receipt-mark").click();
await page.getByTestId("auditor-drawer").waitFor();
const snippet = await page.getByTestId("plaintext-compare").innerText();
const preview = await page.getByTestId("ciphertext-compare").innerText();
await page.screenshot({ path: path.join(evidence, "04-auditor-drawer.png") });

assert(answer.includes(uiCanary), "页面解开的回答包含检索到的代号");
assert(!answer.includes(distractor), "未命中的食堂段落没有进入加密提示词");
assert(snippet.includes(uiCanary), "核对抽屉展示了加密前的命中片段");
assert(!preview.includes(uiCanary), "核对抽屉的密文栏没有明文");
assert(receiptState === "verified", "页面回执标记为已验证");
assert(networkBodies.length === 1, "浏览器只发出了一次聊天请求");
const network = networkBodies[0];
assert(!network.includes(uiCanary) && !network.includes("finance reference"), "F12 请求体没有明文");
const networkJson = JSON.parse(network);
assert(typeof networkJson.messages === "string" && networkJson.stream === false, "F12 里 messages 是密文字符串");
fs.writeFileSync(path.join(evidence, "browser-network-request.json"), `${JSON.stringify(networkJson, null, 2)}\n`);

const routerLogAfter = fs.readFileSync(path.join(root, ".run", "router.log"), "utf8");
assert(!routerLogAfter.includes(uiCanary) && !routerLogAfter.includes("番茄牛腩"), "UI 请求之后路由日志仍然没有文档原文");
assert(routerLogAfter.includes(networkJson.messages.slice(0, 48)), "路由日志头部与浏览器发出的密文一致");

fs.writeFileSync(
  path.join(evidence, "summary.json"),
  `${JSON.stringify(
    {
      web,
      router,
      tee,
      tamperReason,
      wrongReason,
      receiptState,
      usageRequests: usage.requests,
      networkMessagesIsString: typeof networkJson.messages === "string",
      networkMessagesPrefix: networkJson.messages.slice(0, 48),
      answerHasCanary: answer.includes(canary),
      answerHasDistractor: answer.includes(distractor),
    },
    null,
    2,
  )}\n`,
);

await browser.close();
console.log(`evidence ${evidence}`);
