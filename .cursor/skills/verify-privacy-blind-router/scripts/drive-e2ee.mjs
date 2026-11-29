/**
 * Drive the e2ee-chat feature against the live workbench.
 * Run from the repo root: node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const web = "http://127.0.0.1:4317";
const question = "验证密文通道的口令是青岚-7741吗？";
const canary = "青岚-7741";
const evidence = path.join(root, ".cursor/skills/verify-privacy-blind-router/evidence/e2ee-chat");

fs.mkdirSync(evidence, { recursive: true });

function fail(message) {
  console.error(`FAIL ${message}`);
  process.exitCode = 1;
  throw new Error(message);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const networkBodies = [];
page.on("request", (request) => {
  if (request.method() === "POST" && request.url() === "http://127.0.0.1:8640/v1/chat/completions") {
    networkBodies.push(request.postData() || "");
  }
});

try {
  await page.goto(web);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="lock-status"]')?.getAttribute("data-state") === "verified",
    null,
    { timeout: 15000 },
  );
  const sendDisabledBefore = await page.getByTestId("send-button").isDisabled();
  if (!sendDisabledBefore) fail("Send was enabled before a question was typed");

  await page.getByTestId("chat-input").fill(question);
  await page.getByTestId("send-button").click();
  await page.getByTestId("assistant-text").waitFor({ timeout: 20000 });

  const answer = await page.getByTestId("assistant-text").innerText();
  const preview = await page.getByTestId("request-preview").innerText();
  const receiptState = await page.getByTestId("receipt").getAttribute("data-state");
  const receiptText = await page.getByTestId("receipt").innerText();
  if (!answer.includes(canary) || !answer.includes("本地存根")) {
    fail(`decrypted answer missing canary or stub label: ${answer.slice(0, 180)}`);
  }
  if (receiptState !== "verified") fail(`receipt state ${receiptState}`);
  if (!receiptText.includes("zeroRetention: true") || !receiptText.includes("stream: false")) {
    fail("receipt text missing zero-retention flags");
  }
  if (preview.includes(canary)) fail("request preview contains the question canary");
  if (networkBodies.length !== 1) fail(`expected one chat POST, saw ${networkBodies.length}`);

  const networkJson = JSON.parse(networkBodies[0]);
  if (networkJson.stream !== false || typeof networkJson.messages !== "string") {
    fail("network body is not a stream:false ciphertext envelope");
  }
  if (networkBodies[0].includes(canary)) fail("network body contains the question canary");

  const routerLog = fs.readFileSync(path.join(root, ".run/router.log"), "utf8");
  const prefix = networkJson.messages.slice(0, 48);
  if (!routerLog.includes("[BLIND-ROUTER][CIPHERTEXT-ONLY]") || !routerLog.includes(prefix)) {
    fail("router log is missing the ciphertext demo line for this request");
  }
  if (routerLog.includes(canary)) fail("router log contains the question canary");

  await page.screenshot({ path: path.join(evidence, "e2ee-after.png"), fullPage: true });
  const aria = await page.locator("main").ariaSnapshot();
  fs.writeFileSync(path.join(evidence, "e2ee.aria.txt"), `${aria}\n`);
  fs.writeFileSync(path.join(evidence, "browser-network-request.json"), `${JSON.stringify(networkJson, null, 2)}\n`);
  const excerpt = routerLog
    .split("\n")
    .filter((line) => line.includes("CIPHERTEXT-ONLY") || line.includes("盲路由演示日志") || line.startsWith("========"))
    .join("\n");
  fs.writeFileSync(path.join(evidence, "router-log-excerpt.txt"), `${excerpt}\n`);
  fs.writeFileSync(
    path.join(evidence, "summary.json"),
    `${JSON.stringify(
      {
        feature: "e2ee-chat",
        question,
        receiptState,
        messagesIsString: true,
        stream: false,
        ciphertextPrefix: prefix,
        answerHasCanary: true,
        routerLogHasCanary: false,
      },
      null,
      2,
    )}\n`,
  );
  console.log(`evidence ${evidence}`);
} finally {
  await browser.close();
}
