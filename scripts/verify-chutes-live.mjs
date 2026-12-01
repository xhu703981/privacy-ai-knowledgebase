/**
 * Browser half of the live Chutes check.
 * The shell wrapper starts 8641 with the key and then runs this file.
 * This file does not read the API key.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { chromium } from "playwright";

const web = process.env.WEB_URL || "http://127.0.0.1:4317";
const canary = process.env.CHUTES_LIVE_CANARY || "CANARY-LIVE-8841";
const passphrase = process.env.VAULT_PASSPHRASE || "vault-demo-passphrase";
let failed = 0;

function report(ok, name, detail = "") {
  const line = `${ok ? "PASS" : "FAIL"} ${name}${detail ? ` ${detail}` : ""}`;
  if (ok) console.log(line);
  else {
    failed += 1;
    console.error(line);
  }
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const networkBodies = [];
page.on("request", (request) => {
  if (request.method() === "POST" && request.url().includes("/v1/chat/completions")) {
    networkBodies.push(request.postData() || "");
  }
});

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
  report(attested && drawer.includes("Intel TDX DCAP: ran, status UpToDate"), "dcap-uptodate");
  report(attested && drawer.includes("TD debug: disabled") && !drawer.includes("not disabled"), "debug-disabled");
  report(attested && drawer.includes("the browser recomputed the same value"), "report-data-binding");
  report(attested && drawer.includes("NVIDIA GPU: ran and passed"), "gpu-attestation");
  report(attested && drawer.includes("Key-possession signature: checked"), "rsa-possession");
  report(
    attested && drawer.includes("Intel DCAP status is UpToDate and the NVIDIA GPU attestation passed."),
    "attestation-claim",
  );
  if (!attested) {
    report(false, "e2ee-canary", "not sent because attestation did not pass");
    report(false, "ciphertext-request", "not sent");
  } else {
    const note = path.join(os.tmpdir(), "chutes-live-note.txt");
    fs.writeFileSync(note, `The live reference code is ${canary}.\n`);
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
    await page.getByTestId("vault-lock").waitFor({ timeout: 20000 });
    await page.getByRole("button", { name: "Close vault" }).click();
    await page.getByTestId("workspace-select").selectOption("general");
    await page.getByTestId("vault-status").click();
    await page.getByTestId("vault-upload").setInputFiles(note);
    await page.locator('[data-testid="vault-doc"]').first().waitFor({ timeout: 20000 });
    await page.getByRole("button", { name: "Close vault" }).click();
    await page.getByTestId("chat-input").fill("Which live reference code is recorded?");
    await page.getByTestId("send-button").click();
    await page.getByTestId("assistant-text").waitFor({ timeout: 180000 });
    const answer = await page.getByTestId("assistant-text").innerText();
    const body = networkBodies[0] || "";
    let posted = false;
    try {
      const json = JSON.parse(body);
      posted =
        networkBodies.length === 1 &&
        json.stream === false &&
        json.provider === "chutes" &&
        typeof json.ciphertext === "string" &&
        !body.includes(canary) &&
        !body.includes("live reference code");
    } catch {
      posted = false;
    }
    report(posted, "ciphertext-request", `posts=${networkBodies.length}`);
    report(answer.includes(canary), "e2ee-canary", answer.includes(canary) ? "" : `answer=${answer.slice(0, 180).replace(/\s+/g, " ")}`);
    fs.unlinkSync(note);
  }
} catch (error) {
  report(false, "live-ui", error instanceof Error ? error.message.slice(0, 300) : "browser check failed");
} finally {
  await browser.close();
}

if (failed) process.exit(1);
