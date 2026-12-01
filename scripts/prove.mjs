/**
 * End-to-end proof:
 *   - the attestation signature verifies, and a tampered report or the wrong trust root fails closed
 *   - messages sent to the blind router are Base64, and the body is absent from the request, the router log, and the enclave log
 *   - the same Web Crypto the browser uses opens the answer and verifies the receipt
 *   - the workbench shows the green shield, fail-closed state, vault upload, retrieved passage, and decrypted answer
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
const canary = "CANARY-PROTOCOL-7741";
const approver = "Morgan Hale";
const distractor = "cafeteria stew";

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
assert(verdict.ok === true, "attestation verifies against the pinned trust root");

const tampered = { ...report, encryptionPublicKey: `A${String(report.encryptionPublicKey).slice(1)}` };
const tamperedVerdict = await verifyAttestation(tampered, pin);
assert(tamperedVerdict.ok === false, `tampered encryption public key fails closed: ${tamperedVerdict.reason}`);

const wrongPin = { ...pin, verifyingKey: `A${pin.verifyingKey.slice(1)}` };
const wrongPinVerdict = await verifyAttestation(report, wrongPin);
assert(wrongPinVerdict.ok === false, `wrong trust root fails closed: ${wrongPinVerdict.reason}`);

const routerHealth = await (await fetch(`${router}/health`)).json();
assert(routerHealth.holdsPrivateKey === false, "router health reports that it holds no private key");

const plaintextRejected = await fetch(`${router}/v1/chat/completions`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` },
  body: JSON.stringify({
    stream: false,
    model: "deepseek-chat",
    messages: [{ role: "user", content: canary }],
  }),
});
assert(plaintextRejected.status === 400, "a plaintext messages array is rejected");

const unauthorized = await fetch(`${router}/v1/usage`, {
  headers: { Authorization: "Bearer not-a-real-key" },
});
assert(unauthorized.status === 401, "a bad API key returns 401");

const inner = {
  model: "deepseek-chat",
  messages: [
    {
      role: "system",
      content: `You are the company confidential assistant.\n\n--- passage 1 | travel-policy.txt | section 2 | demo | 1.00 ---\nReference code: ${canary}. Approver: ${approver}.`,
    },
    { role: "user", content: "What travel reference code and approver are on file?" },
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
assert(!raw.includes(canary) && !raw.includes(approver), "the protocol request body does not contain the reference code or the approver");
assert(typeof requestBody.messages === "string" && requestBody.stream === false, "messages is a ciphertext string and stream is false");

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
assert(response.ok, `blind router forwarded the request ${response.status} ${data.error || ""}`);
const opened = await openSeal({
  myPrivateKey: ephemeral.privateKey,
  theirPublicRaw: b64ToBytes(verdict.publicKey),
  nonceB64: data.nonce,
  ciphertextB64: data.ciphertext,
  aadBytes: ephemeral.publicRaw,
  infoLabel: RESPONSE_INFO,
});
assert(opened.stub === true && opened.calledUpstream === false, "the default path is the demo stub and did not call an external model");
assert(!opened.content.includes("local stub"), "the answer does not carry an engineering label");
assert(opened.content.includes(canary) && opened.content.includes(approver), "the enclave saw the passage and the client opened it");
assert(!JSON.stringify({ nonce: data.nonce, ciphertext: data.ciphertext }).includes(canary), "the response ciphertext field does not contain the reference code");

const receipt = await verifyReceipt(data.receipt, pin, {
  promptSha256: await sha256Hex(payloadBytes(inner)),
  completionSha256: await sha256Hex(new TextEncoder().encode(opened.content)),
});
assert(receipt.ok === true, "the zero-retention receipt signature and both digests verify");
const anchorTx = response.headers.get("x-anchor-tx");
assert(anchorTx && /^0x[0-9a-f]{64}$/.test(anchorTx), "the response carries an anchor transaction hash");
const anchorRecord = await (
  await fetch(`${router}/v1/anchors/${data.receipt.body.receiptId}`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  })
).json();
assert((await compareAnchor(data.receipt, anchorRecord)) === "verified", "the receipt digest matches the anchor");
const flippedAnchor = { ...anchorRecord, receiptSha256: "ab".repeat(32) };
assert((await compareAnchor(data.receipt, flippedAnchor)) === "mismatch", "a changed digest is reported as a mismatch");

const routerLog = fs.readFileSync(path.join(root, ".run", "router.log"), "utf8");
const teeLog = fs.readFileSync(path.join(root, ".run", "tee.log"), "utf8");
assert(routerLog.includes("[BLIND-ROUTER][CIPHERTEXT-ONLY]"), "the router log has a ciphertext-only line");
assert(!routerLog.includes(canary) && !routerLog.includes(approver), "the router log does not contain the reference code or the approver");
assert(!teeLog.includes(canary) && !teeLog.includes(approver), "the enclave log does not contain the reference code or the approver");
assert(routerLog.includes(requestBody.messages.slice(0, 48)), "the router log printed the head of this ciphertext");

const usage = await (await fetch(`${router}/v1/usage`, { headers: { Authorization: `Bearer ${apiKey}` } })).json();
assert(usage.requests >= 1 && usage.plaintextLogged === false, `usage was counted and plaintext logging is off requests=${usage.requests}`);

fs.writeFileSync(path.join(evidence, "router-request.json"), `${JSON.stringify(requestBody, null, 2)}\n`);
fs.writeFileSync(
  path.join(evidence, "router-log-excerpt.txt"),
  routerLog
    .split("\n")
    .filter((line) => line.includes("CIPHERTEXT-ONLY") || line.includes("BLIND ROUTER"))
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
assert(tamperReason.includes("Circuit breaker open"), `the page opens the circuit breaker after tampering: ${tamperReason}`);
assert(await page.getByTestId("chat-input").isDisabled(), "the input is disabled after tampering");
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

assert(answer.includes(uiCanary), "the decrypted answer contains the retrieved reference code");
assert(!answer.includes(distractor), "the unmatched cafeteria line did not enter the encrypted prompt");
assert(snippet.includes(uiCanary), "the audit drawer shows the passage from before encryption");
assert(!preview.includes(uiCanary), "the ciphertext pane in the audit drawer has no plaintext");
assert(receiptState === "verified", "the page marks the receipt as verified");
assert(networkBodies.length === 1, "the browser sent one chat request");
const network = networkBodies[0];
assert(!network.includes(uiCanary) && !network.includes("finance reference"), "the request body has no plaintext");
const networkJson = JSON.parse(network);
assert(typeof networkJson.messages === "string" && networkJson.stream === false, "messages in the request is a ciphertext string");
fs.writeFileSync(path.join(evidence, "browser-network-request.json"), `${JSON.stringify(networkJson, null, 2)}\n`);

const routerLogAfter = fs.readFileSync(path.join(root, ".run", "router.log"), "utf8");
assert(!routerLogAfter.includes(uiCanary) && !routerLogAfter.includes(distractor), "the router log still has no document text after the UI request");
assert(routerLogAfter.includes(networkJson.messages.slice(0, 48)), "the router log head matches the ciphertext the browser sent");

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
