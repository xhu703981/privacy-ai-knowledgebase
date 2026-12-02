/**
 * Drive the commercial workbench: green/red shield, canary, and chain anchor.
 * Run from the repo root:
 *   node .cursor/skills/verify-privacy-blind-router/scripts/drive-e2ee.mjs
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { spawnSync } from "node:child_process";
import { compareAnchor } from "../../../../shared/protocol.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const web = "http://127.0.0.1:4317";
const canary = "CANARY-FINANCE-5501";
const evidence = path.join(root, ".cursor/skills/verify-privacy-blind-router/evidence/workbench");

fs.mkdirSync(evidence, { recursive: true });

function fail(message) {
  console.error(`FAIL ${message}`);
  process.exitCode = 1;
  throw new Error(message);
}

function restoreEnv(saved, keys) {
  for (const key of keys) {
    if (saved[key] == null) delete process.env[key];
    else process.env[key] = saved[key];
  }
}

const envKeys = [
  "MOCK_MODE",
  "TEE_PROVIDER",
  "LLM_API_KEY",
  "LLM_BASE_URL",
  "PHALA_API_KEY",
  "PHALA_BASE_URL",
  "NEAR_AI_API_KEY",
  "NEAR_AI_BASE_URL",
  "ATTESTATION_URL",
  "ATTESTATION_API_KEY",
];
const savedEnv = Object.fromEntries(envKeys.map((key) => [key, process.env[key]]));

const venvPython = path.join(root, "tee-enclave-mock/.venv/bin/python");
const pythonBin = process.env.PYTHON || (fs.existsSync(venvPython) ? venvPython : "python3");

function probe(command, input) {
  const proc = spawnSync(pythonBin, ["-m", "tee_enclave.probe", command], {
    cwd: root,
    input: input ? JSON.stringify(input) : "",
    encoding: "utf8",
    env: { ...process.env, PYTHONPATH: path.join(root, "tee-enclave-mock/src") },
  });
  if (proc.status !== 0) {
    fail(proc.stderr?.slice(0, 400) || `${command} probe failed`);
  }
  return JSON.parse(proc.stdout);
}

let fallbackReport = "";
try {
  process.env.MOCK_MODE = "true";
  process.env.TEE_PROVIDER = "openai-compatible";
  process.env.LLM_API_KEY = "sk-test-not-real";
  process.env.LLM_BASE_URL = "http://127.0.0.1:1/v1";
  const forcedStub = probe("complete", {
    messages: [{ role: "user", content: "Hello" }],
    model: "deepseek-chat",
  });
  if (forcedStub.calledUpstream !== false || forcedStub.attempted) {
    fail("MOCK_MODE=true still attempted an upstream call");
  }

  process.env.MOCK_MODE = "false";
  process.env.TEE_PROVIDER = "phala-redpill";
  delete process.env.PHALA_API_KEY;
  delete process.env.PHALA_BASE_URL;
  delete process.env.LLM_API_KEY;
  const phala = probe("complete", {
    messages: [{ role: "user", content: "What does the policy say?" }],
    model: "deepseek-chat",
  });
  if (phala.calledUpstream !== false || phala.stub !== true || phala.attempted !== "phala-redpill") {
    fail(`Phala without credentials did not fall back honestly: ${phala.attempted}`);
  }
  if (/PHALA|NOT_WIRED|local stub/i.test(phala.content)) {
    fail("Phala fallback answer contains an engineering banner");
  }

  process.env.TEE_PROVIDER = "near-ai";
  delete process.env.NEAR_AI_API_KEY;
  delete process.env.NEAR_AI_BASE_URL;
  const near = probe("complete", {
    messages: [{ role: "user", content: "What does the policy say?" }],
    model: "deepseek-chat",
  });
  if (near.calledUpstream !== false || near.stub !== true || near.attempted !== "near-ai") {
    fail(`NEAR without credentials did not fall back honestly: ${near.attempted}`);
  }

  process.env.ATTESTATION_URL = "http://127.0.0.1:1/attestation";
  process.env.ATTESTATION_API_KEY = "not-a-real-key";
  const remote = probe("remote");
  if (remote.status !== "fallback") {
    fail(`dead attestation URL returned ${remote.status}, expected fallback`);
  }

  fallbackReport = [
    "MOCK_MODE=true with a key set: calledUpstream=false",
    "phala-redpill without credentials: stub fallback, attempted=phala-redpill",
    "near-ai without base URL or key: stub fallback, attempted=near-ai",
    "ATTESTATION_URL to a closed port: status=fallback, not fetched",
  ].join("\n");
  fs.writeFileSync(path.join(evidence, "fallback.txt"), `${fallbackReport}\n`);
  console.log("ok  adapter fallback");
} finally {
  restoreEnv(savedEnv, envKeys);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const networkBodies = [];
let chatResponse = null;
page.on("request", (request) => {
  if (request.method() === "POST" && request.url() === "http://127.0.0.1:8640/v1/chat/completions") {
    networkBodies.push(request.postData() || "");
  }
});
page.on("response", async (response) => {
  if (response.request().method() !== "POST" || response.url() !== "http://127.0.0.1:8640/v1/chat/completions") return;
  try {
    chatResponse = await response.json();
  } catch {
    chatResponse = null;
  }
});

try {
  await page.goto(web);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "verified",
    null,
    { timeout: 15000 },
  );
  const greenText = await page.getByTestId("security-badge").innerText();
  if (!greenText.includes("Hardware E2EE Verified")) fail(`green badge text: ${greenText}`);
  if (await page.getByTestId("chat-input").isDisabled()) fail("question box disabled while the badge is green");
  if (await page.getByTestId("scenario-finance").isDisabled()) fail("scenario card disabled while the badge is green");
  await page.screenshot({ path: path.join(evidence, "idle.png") });

  await page.route("**/v1/attestation", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const key = String(json.encryptionPublicKey || "");
    json.encryptionPublicKey = `${key.startsWith("A") ? "B" : "A"}${key.slice(1)}`;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(json),
    });
  });
  await page.reload();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "failed",
    null,
    { timeout: 15000 },
  );
  const redText = await page.getByTestId("security-badge").innerText();
  if (!redText.includes("Circuit breaker open")) fail(`fused badge text: ${redText}`);
  if (!(await page.getByTestId("chat-input").isDisabled())) fail("question box still enabled after tamper");
  if (!(await page.getByTestId("send-button").isDisabled())) fail("send still enabled after tamper");
  if (!(await page.getByTestId("scenario-finance").isDisabled())) fail("scenario card still enabled after tamper");
  await page.screenshot({ path: path.join(evidence, "fused.png") });

  await page.unroute("**/v1/attestation");
  await page.reload();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "verified",
    null,
    { timeout: 15000 },
  );

  const fixture = path.join(evidence, "finance-note.txt");
  fs.writeFileSync(fixture, "Finance reference code CANARY-FINANCE-5501 is recorded for the Q4 close.\n");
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
  await page.getByTestId("vault-upload").setInputFiles(fixture);
  await page.locator('[data-testid="vault-doc"]').first().waitFor({ timeout: 15000 });
  await page.getByRole("button", { name: "Close vault" }).click();
  await page.getByTestId("scenario-finance").click();
  await page.getByTestId("assistant-text").waitFor({ timeout: 20000 });

  const answer = await page.getByTestId("assistant-text").innerText();
  const question = await page.getByTestId("user-message").innerText();
  const mark = await page.getByTestId("receipt-mark").innerText();
  const markState = await page.getByTestId("receipt-mark").getAttribute("data-state");
  if (!answer.includes(canary)) fail(`answer missing restored canary: ${answer.slice(0, 180)}`);
  if (answer.includes("local stub") || answer.includes("cafeteria stew")) fail("answer includes an engineering banner");
  if (!question.includes("finance reference")) fail("scenario card did not send the finance question");
  if (markState !== "verified" || mark.trim() !== "[Verified E2EE]") fail(`receipt mark ${markState} ${mark}`);

  const mainText = await page.locator("main").innerText();
  if (/X25519|Base64|8640|8641|mock-v1|MRENCLAVE/i.test(mainText)) {
    fail("engineering noise is visible on the conversation surface");
  }
  if (networkBodies.length !== 1) fail(`expected one chat POST, saw ${networkBodies.length}`);
  const networkJson = JSON.parse(networkBodies[0]);
  if (networkJson.stream !== false || typeof networkJson.messages !== "string") {
    fail("network body is not a stream:false ciphertext envelope");
  }
  if (networkBodies[0].includes(canary) || networkBodies[0].includes("finance reference")) {
    fail("network body contains plaintext");
  }

  const routerLog = fs.readFileSync(path.join(root, ".run/router.log"), "utf8");
  const prefix = networkJson.messages.slice(0, 48);
  if (!routerLog.includes("[BLIND-ROUTER][CIPHERTEXT-ONLY]") || !routerLog.includes(prefix)) {
    fail("router log is missing the ciphertext demo line for this request");
  }
  if (routerLog.includes(canary)) {
    fail("router log contains document plaintext");
  }

  await page.screenshot({ path: path.join(evidence, "answer.png") });
  fs.writeFileSync(path.join(evidence, "answer.aria.txt"), `${await page.locator("main").ariaSnapshot()}\n`);

  await page.getByTestId("receipt-mark").click();
  await page.getByTestId("auditor-drawer").waitFor();
  const fingerprint = (await page.getByTestId("hardware-fingerprint").innerText()).trim();
  const txHash = (await page.getByTestId("anchor-tx").innerText()).trim();
  const anchorStatus = await page.getByTestId("anchor-status").innerText();
  const anchorMode = await page.getByTestId("anchor-mode").innerText();
  const plain = await page.getByTestId("plaintext-compare").innerText();
  const cipher = await page.getByTestId("ciphertext-compare").innerText();
  const source = await page.getByTestId("inference-source").innerText();
  if (!/^[0-9a-f]{64}$/.test(fingerprint)) fail(`fingerprint ${fingerprint}`);
  if (!/^0x[0-9a-f]{64}$/.test(txHash)) fail(`anchor tx ${txHash}`);
  if (!anchorStatus.includes("Verified")) fail(`anchor status ${anchorStatus}`);
  if (!anchorMode.toLowerCase().includes("simulated")) fail(`anchor mode ${anchorMode}`);
  if (!plain.includes(canary)) fail("drawer plaintext lost the canary");
  if (cipher.includes(canary)) fail("drawer ciphertext block contains the canary");
  if (!source.includes("Demo stub")) fail(`inference source ${source}`);

  if (!chatResponse?.receipt) fail("chat response had no receipt");
  const anchorRes = await fetch(`http://127.0.0.1:8640/v1/anchors/${chatResponse.receipt.body.receiptId}`, {
    headers: { Authorization: "Bearer sk-demo-blind-router" },
  });
  if (!anchorRes.ok) fail(`anchor lookup ${anchorRes.status}`);
  const anchorRecord = await anchorRes.json();
  if (anchorRecord.txHash !== txHash) fail("drawer tx hash does not match the ledger");
  if ((await compareAnchor(chatResponse.receipt, anchorRecord)) !== "verified") fail("compareAnchor rejected a fresh anchor");
  const flipped = { ...anchorRecord, receiptSha256: "ab".repeat(32) };
  if ((await compareAnchor(chatResponse.receipt, flipped)) !== "mismatch") fail("compareAnchor missed a flipped receipt hash");

  const instance = fs.readFileSync(path.join(root, ".run/instance.env"), "utf8");
  const ledgerLine = instance.split("\n").find((line) => line.startsWith("ANCHOR_LEDGER="));
  const ledgerPath = ledgerLine ? ledgerLine.slice("ANCHOR_LEDGER=".length) : path.join(root, "data/anchor-ledger.json");
  const ledger = fs.readFileSync(ledgerPath, "utf8");
  if (ledger.includes(canary) || ledger.includes(prefix)) fail("anchor ledger contains plaintext or ciphertext");

  const unauthorized = await fetch("http://127.0.0.1:8640/v1/usage", {
    headers: { Authorization: "Bearer not-a-real-key" },
  });
  if (unauthorized.status !== 401) fail(`bad api key returned ${unauthorized.status}`);
  const routerAfter = fs.readFileSync(path.join(root, ".run/router.log"), "utf8");
  if (routerAfter.includes("not-a-real-key") || routerAfter.includes(canary)) {
    fail("router log captured a rejected key or the canary");
  }

  await page.screenshot({ path: path.join(evidence, "drawer.png") });
  fs.writeFileSync(path.join(evidence, "drawer.aria.txt"), `${await page.locator("body").ariaSnapshot()}\n`);
  fs.writeFileSync(path.join(evidence, "browser-network-request.json"), `${JSON.stringify(networkJson, null, 2)}\n`);
  const excerpt = routerAfter
    .split("\n")
    .filter(
      (line) =>
        line.includes("CIPHERTEXT-ONLY") ||
        line.includes("[ANCHOR]") ||
        line.includes("BLIND ROUTER") ||
        line.startsWith("========"),
    )
    .join("\n");
  fs.writeFileSync(path.join(evidence, "router-log-excerpt.txt"), `${excerpt}\n`);
  fs.writeFileSync(
    path.join(evidence, "summary.json"),
    `${JSON.stringify(
      {
        feature: "commercial-workbench",
        badgeVerified: true,
        badgeFused: true,
        question: "Which finance reference code is recorded?",
        receiptState: markState,
        messagesIsString: true,
        stream: false,
        ciphertextPrefix: prefix,
        answerHasCanary: true,
        routerLogHasCanary: false,
        anchorTx: txHash,
        anchorStatus: "verified",
        anchorMismatchDetected: true,
        unauthorizedStatus: 401,
        fallback: fallbackReport.split("\n"),
      },
      null,
      2,
    )}\n`,
  );
  console.log(`evidence ${evidence}`);
} finally {
  await browser.close();
}
