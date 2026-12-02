/**
 * Browser proof for the encrypted vault.
 * The answer is produced by the mock enclave stub. This machine has no Chutes key,
 * so this does not prove a live Chutes round trip.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const web = process.env.WEB_URL || "http://127.0.0.1:4317";
const canary = "CANARY-PDF-8841";
const evidence = path.join(root, "evidence", "kb-vault");
const artifacts = "/opt/cursor/artifacts";
fs.mkdirSync(evidence, { recursive: true });
fs.mkdirSync(artifacts, { recursive: true });

const failures = [];
function report(ok, name, detail = "") {
  const line = `${ok ? "PASS" : "FAIL"} ${name}${!ok && detail ? `: ${detail}` : ""}`;
  console.log(line);
  if (!ok) failures.push(line);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const networkBodies = [];
page.on("request", (request) => {
  if (request.method() === "POST" && request.url() === "http://127.0.0.1:8640/v1/chat/completions") {
    networkBodies.push(request.postData() || "");
  }
});

async function shot(name) {
  const file = path.join(evidence, name);
  await page.screenshot({ path: file });
  fs.copyFileSync(file, path.join(artifacts, name));
}

try {
  await page.goto(web);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "verified",
    null,
    { timeout: 20000 },
  );
  const vaultCalls = [];
  page.on("request", (request) => {
    const url = request.url();
    if (!url.includes(":8642/")) return;
    if (/\/(health|vault\/status|vault\/init|vault\/unlock)(?:\?|$)/.test(url)) return;
    vaultCalls.push({ url, authorization: request.headers().authorization || "" });
  });
  await page.getByTestId("vault-status").waitFor();
  await page.getByTestId("workspace-select").waitFor();
  const idleStatus = await page.getByTestId("vault-status").innerText();
  await shot("kb-idle.png");

  await page.getByTestId("vault-status").click();
  await page.getByTestId("vault-modal").waitFor();
  await shot("kb-vault-modal.png");
  if (await page.getByTestId("vault-unlock").count()) {
    await page.getByTestId("vault-passphrase").fill("vault-demo-passphrase");
    await page.getByTestId("vault-unlock").click();
  }
  await page.getByTestId("vault-lock").waitFor({ timeout: 20000 });
  const stored = await page.evaluate(() => ({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) }));
  if (stored.local.length || stored.session.length) {
    throw new Error("the vault session was written to browser storage");
  }
  await page.getByRole("button", { name: "Close vault" }).click();
  await page.getByTestId("workspace-select").selectOption("legal");
  await page.waitForFunction(() => document.querySelector("#workspace-select")?.value === "legal");
  await page.getByTestId("scenario-policy").click();
  await page.getByTestId("assistant-text").waitFor({ timeout: 20000 });
  const answer = await page.getByTestId("assistant-text").innerText();
  const sources = await page.getByTestId("source-tag").allInnerTexts();
  await shot("kb-answer.png");
  await page.getByTestId("receipt-mark").click();
  await page.getByTestId("auditor-drawer").waitFor();
  const drawer = await page.getByTestId("auditor-drawer").innerText();
  const rows = await page.getByTestId("chunk-provenance-row").allInnerTexts();
  const pdfRow = rows.find((row) => row.includes("acme-policy.pdf") && row.includes("p. 2")) || "";
  const sha = pdfRow.match(/[0-9a-f]{64}/)?.[0] || "";
  await shot("kb-drawer.png");

  const routerLog = fs.readFileSync(path.join(root, ".run/router.log"), "utf8");
  const instance = fs.readFileSync(path.join(root, ".run/instance.env"), "utf8");
  const ledgerLine = instance.split("\n").find((line) => line.startsWith("ANCHOR_LEDGER="));
  const ledgerPath = ledgerLine ? ledgerLine.slice("ANCHOR_LEDGER=".length) : path.join(root, "data/anchor-ledger.json");
  const ledger = fs.existsSync(ledgerPath) ? fs.readFileSync(ledgerPath, "utf8") : "";
  const wire = networkBodies.join("\n");
  const answerOk = answer.includes(canary) && !answer.toLowerCase().includes("local stub");
  const sourceOk = sources.some((source) => source.includes("acme-policy.pdf") && source.includes("p. 2"));
  const shaOk = /^[0-9a-f]{64}$/.test(sha) && drawer.includes(sha);
  const routerOk = !routerLog.includes(canary) && routerLog.includes("[BLIND-ROUTER][CIPHERTEXT-ONLY]") && !wire.includes(canary);
  const ledgerOk = !ledger.includes(canary);
  const vaultAuthOk =
    vaultCalls.length > 0 &&
    vaultCalls.every((call) => call.authorization.startsWith("Bearer ") && !call.url.includes("token="));
  const e2eOk = answerOk && sourceOk && shaOk && routerOk && ledgerOk && vaultAuthOk;
  report(e2eOk, "6-e2e-blind-routing", `answer=${answerOk} source=${sourceOk} sha=${shaOk} router=${routerOk} ledger=${ledgerOk} vaultAuth=${vaultAuthOk}`);
  console.log("e2e channel: mock enclave. No Chutes API key is present, so live Chutes inference was not run.");
  console.log(`idle vault status: ${idleStatus.replace(/\n/g, " | ")}`);

  await page.route("**/v1/attestation", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const key = String(json.encryptionPublicKey || "");
    json.encryptionPublicKey = `${key.startsWith("A") ? "B" : "A"}${key.slice(1)}`;
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(json) });
  });
  await page.reload();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "failed",
    null,
    { timeout: 20000 },
  );
  const fused = await page.getByTestId("security-badge").innerText();
  await shot("kb-fused.png");
  report(fused.includes("Circuit breaker open"), "fused-screenshot", fused);
} catch (error) {
  report(false, "6-e2e-blind-routing", error instanceof Error ? error.message : String(error));
} finally {
  await browser.close();
}

if (failures.length) process.exit(1);
