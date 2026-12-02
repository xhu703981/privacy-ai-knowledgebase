/**
 * Browser half of the four-service Chutes check.
 * The shell starts the stack and passes fixture paths. This file does not read the API key.
 */
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";

const web = process.env.WEB_URL || "http://127.0.0.1:4317";
const canary = process.env.CHUTES_LIVE_CANARY || "CANARY-LIVE-E2E-5521";
const passphrase = process.env.VAULT_PASSPHRASE || "vault-demo-passphrase";
const pdfPath = process.env.E2E_PDF || "";
const xlsxPath = process.env.E2E_XLSX || "";
const clauseNeedle = "250,000";
let failed = 0;

function report(ok, name, detail = "") {
  const line = `${ok ? "PASS" : "FAIL"} ${name}${detail ? ` ${detail}` : ""}`;
  if (ok) console.log(line);
  else {
    failed += 1;
    console.error(line);
  }
}

function blobBytes(body) {
  try {
    const json = JSON.parse(body);
    if (typeof json.ciphertext !== "string") return 0;
    return Buffer.from(json.ciphertext, "base64").length;
  } catch {
    return 0;
  }
}

if (!pdfPath || !xlsxPath || !fs.existsSync(pdfPath) || !fs.existsSync(xlsxPath)) {
  report(false, "fixtures", "pdf and xlsx paths are missing");
  process.exit(1);
}

const shotDir = path.join(process.cwd(), "evidence", "live");
fs.mkdirSync(shotDir, { recursive: true });

function clip(text) {
  return text.replace(/\s+/g, " ").trim().slice(0, 300);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });

async function saveShot(name) {
  await page.screenshot({ path: path.join(shotDir, name) });
  console.log(`screenshot ${name}`);
}
const networkBodies = [];
page.on("request", (request) => {
  if (request.method() === "POST" && request.url().includes("/v1/chat/completions")) {
    networkBodies.push(request.postData() || "");
  }
});

async function unlockAndUpload() {
  await page.getByTestId("vault-status").click();
  await page.getByTestId("vault-modal").waitFor();
  if (await page.getByTestId("vault-init").count()) {
    await page.getByTestId("vault-passphrase").fill(passphrase);
    await page.getByTestId("vault-init").click();
    await page.getByTestId("vault-unlock").waitFor({ timeout: 20000 });
  }
  if (await page.getByTestId("vault-unlock").count()) {
    await page.getByTestId("vault-passphrase").fill(passphrase);
    await page.getByTestId("vault-unlock").click();
  }
  await page.getByTestId("vault-lock").waitFor({ timeout: 30000 });
  const stored = await page.evaluate(() => ({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) }));
  if (stored.local.length || stored.session.length) {
    throw new Error("the vault session was written to browser storage");
  }
  await page.getByRole("button", { name: "Close vault" }).click();
  await page.getByTestId("workspace-select").selectOption("general");
  await page.getByTestId("vault-status").click();
  for (const filePath of [pdfPath, xlsxPath]) {
    const name = path.basename(filePath);
    const before = await page.locator('[data-testid="vault-doc"]').count();
    await page.getByTestId("vault-upload").setInputFiles(filePath);
    await page.locator('[data-testid="vault-doc"]').nth(before).waitFor({ timeout: 90000 });
    const listed = await page.locator('[data-testid="vault-doc"]').allInnerTexts();
    if (!listed.some((text) => text.includes(name))) {
      throw new Error(`upload was not indexed: ${name}`);
    }
  }
  await page.getByRole("button", { name: "Close vault" }).click();
}

async function ask(question, label) {
  const before = networkBodies.length;
  const answersBefore = await page.getByTestId("assistant-text").count();
  const started = Date.now();
  await page.getByTestId("chat-input").fill(question);
  await page.getByTestId("send-button").click();
  try {
    await page.waitForFunction(
      (prior) => {
        const answers = document.querySelectorAll('[data-testid="assistant-text"]').length;
        const error = document.querySelector('[data-testid="chat-error"]');
        return answers > prior || Boolean(error && error.textContent && error.textContent.trim());
      },
      answersBefore,
      { timeout: 240000 },
    );
  } catch (error) {
    console.log(`latency_ms ${Date.now() - started}`);
    console.log(`${label}-answer-text none`);
    await saveShot(`${label}-answer.png`);
    throw error;
  }
  const elapsed = Date.now() - started;
  console.log(`latency_ms ${elapsed}`);
  const turn = page.getByTestId("chutes-turn");
  const attempts = (await turn.count()) ? (await turn.getAttribute("data-attempts")) || "0" : "0";
  const served = (await turn.count()) ? (await turn.getAttribute("data-served-instance")) || "none" : "none";
  const attestMs = (await turn.count()) ? (await turn.getAttribute("data-attest-ms")) || "none" : "none";
  const invokeMs = (await turn.count()) ? (await turn.getAttribute("data-invoke-ms")) || "none" : "none";
  console.log(`attempts=${attempts} served-instance=${served || "none"}`);
  console.log(`timing attest_ms=${attestMs} invoke_ms=${invokeMs}`);
  if (await page.getByTestId("chat-error").count()) {
    const reason = (await page.getByTestId("chat-error").innerText()).replace(/\s+/g, " ").trim();
    console.log(`${label}-answer-text none`);
    await saveShot(`${label}-answer.png`);
    throw new Error(reason || "chat failed");
  }
  const answer = await page.getByTestId("assistant-text").last().innerText();
  console.log(`${label}-answer-text ${clip(answer)}`);
  await saveShot(`${label}-answer.png`);
  const body = networkBodies[networkBodies.length - 1] || "";
  return { answer, body, elapsed, posts: networkBodies.length - before, attempts, served };
}

try {
  await page.goto(web, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => {
      const state = document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state");
      return state === "verified" || state === "failed";
    },
    null,
    { timeout: 180000 },
  );
  const badge = page.getByTestId("security-badge");
  const state = await badge.getAttribute("data-state");
  const channel = await badge.getAttribute("data-channel");
  const badgeText = (await badge.innerText()).replace(/\s+/g, " ").trim();
  const attested = state === "verified" && channel === "chutes" && badgeText.includes("Hardware E2EE Verified");
  report(attested, "attestation-badge", `state=${state} channel=${channel} text=${badgeText}`);
  await badge.click();
  await page.getByTestId("auditor-drawer").waitFor({ timeout: 10000 });
  const detail = await page.getByTestId("hardware-detail").innerText();
  const claim = await page.getByTestId("attestation-claim").innerText();
  const drawer = `${claim}\n${detail}`;
  const modelNamed = drawer.includes("google/gemma-4-31B-turbo-TEE");
  report(attested && drawer.includes("Intel TDX DCAP: ran, status UpToDate"), "dcap-uptodate");
  report(attested && drawer.includes("NVIDIA GPU: ran and passed"), "gpu-attestation");
  report(attested && drawer.includes("the browser recomputed the same value"), "report-data-binding");
  report(attested && modelNamed && !drawer.toLowerCase().includes("mock-v1"), "live-model", modelNamed ? "google/gemma-4-31B-turbo-TEE" : "model-missing");
  const acceptedText = (await page.getByTestId("accepted-instance").innerText()).trim();
  const acceptedId = acceptedText.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i)?.[0] || "";
  report(attested && Boolean(acceptedId), "accepted-instance", acceptedId || acceptedText);
  console.log(`accepted-instance ${acceptedId || "missing"}`);
  await page.getByRole("button", { name: "Close" }).click();

  if (!attested) {
    report(false, "canary-answer", "not sent because attestation did not pass");
    report(false, "semantic-answer", "not sent because attestation did not pass");
  } else {
    await unlockAndUpload();
    const canaryTurn = await ask("Which live reference code is recorded?", "canary");
    const canaryPosted = (() => {
      try {
        const json = JSON.parse(canaryTurn.body);
        return (
          canaryTurn.posts >= 1 &&
          canaryTurn.posts <= 3 &&
          json.stream === false &&
          json.provider === "chutes" &&
          typeof json.ciphertext === "string" &&
          !canaryTurn.body.includes(canary) &&
          !canaryTurn.body.includes("indemnification")
        );
      } catch {
        return false;
      }
    })();
    report(canaryPosted, "ciphertext-request", `posts=${canaryTurn.posts} attempts=${canaryTurn.attempts} served-instance=${canaryTurn.served} blob_bytes=${blobBytes(canaryTurn.body)}`);
    report(blobBytes(canaryTurn.body) > 0 && blobBytes(canaryTurn.body) <= 65536, "request-blob-size", `bytes=${blobBytes(canaryTurn.body)}`);
    report(canaryTurn.answer.includes(canary), "canary-answer");
    console.log(`latency_ms canary=${canaryTurn.elapsed}`);

    await page.getByTestId("receipt-mark").last().click();
    await page.getByTestId("auditor-drawer").waitFor({ timeout: 10000 });
    await saveShot("canary-drawer.png");
    const mode = (await page.getByTestId("retrieval-mode").innerText()).replace(/\s+/g, " ").trim();
    const inference = page.getByTestId("inference-source");
    const provider = await inference.getAttribute("data-provider");
    const fallback = await inference.getAttribute("data-fallback");
    const promptTokens = await inference.getAttribute("data-prompt-tokens");
    const completionTokens = await inference.getAttribute("data-completion-tokens");
    const inferenceText = (await inference.innerText()).replace(/\s+/g, " ").trim();
    report(mode === "Retrieval Mode Hybrid: BM25 + Local ONNX", "retrieval-mode", mode);
    report(provider === "chutes" && fallback === "false" && inferenceText.includes("google/gemma-4-31B-turbo-TEE"), "chutes-answered", `provider=${provider} fallback=${fallback}`);
    if (promptTokens && completionTokens) {
      const prompt = Number(promptTokens);
      const completion = Number(completionTokens);
      const usd = (prompt / 1_000_000) * 0.12 + (completion / 1_000_000) * 0.37;
      console.log(`usage prompt_tokens=${prompt} completion_tokens=${completion} approximate_usd=${usd.toFixed(6)}`);
    } else {
      console.log("usage=not-returned");
    }
    await page.getByRole("button", { name: "Close" }).click();

    const semanticTurn = await ask("What is our maximum financial payout exposure?", "semantic");
    const semanticPosted = (() => {
      try {
        const json = JSON.parse(semanticTurn.body);
        return (
          semanticTurn.posts >= 1 &&
          semanticTurn.posts <= 3 &&
          json.provider === "chutes" &&
          !semanticTurn.body.includes(clauseNeedle) &&
          !semanticTurn.body.includes("indemnification")
        );
      } catch {
        return false;
      }
    })();
    report(semanticPosted, "semantic-ciphertext", `blob_bytes=${blobBytes(semanticTurn.body)}`);
    report(blobBytes(semanticTurn.body) > 0 && blobBytes(semanticTurn.body) <= 65536, "semantic-blob-size", `bytes=${blobBytes(semanticTurn.body)}`);
    const grounded =
      semanticTurn.answer.includes(clauseNeedle) ||
      semanticTurn.answer.includes("250000") ||
      semanticTurn.answer.includes("Clause 9.2");
    report(grounded, "semantic-answer");
    console.log(`latency_ms semantic=${semanticTurn.elapsed}`);
    await page.getByTestId("receipt-mark").last().click();
    await page.getByTestId("auditor-drawer").waitFor({ timeout: 10000 });
    await saveShot("semantic-drawer.png");
    const second = page.getByTestId("inference-source");
    report((await second.getAttribute("data-fallback")) === "false" && (await second.getAttribute("data-provider")) === "chutes", "semantic-not-mock");
  }
} catch (error) {
  report(false, "live-ui", error instanceof Error ? error.message.slice(0, 300) : "browser check failed");
} finally {
  await browser.close();
}

if (failed) process.exit(1);
