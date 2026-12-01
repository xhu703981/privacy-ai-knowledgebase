/**
 * Prove Chutes mode fails closed.
 * A shape-valid quote, a failed-instance id, and a helper that claims UpToDate
 * without a matching report_data must not light the green shield or send chat.
 *
 *   node .cursor/skills/verify-privacy-blind-router/scripts/drive-chutes-fuse.mjs
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { ml_kem768 } from "@noble/post-quantum/ml-kem.js";
import { bytesToB64 } from "../../../../shared/protocol.js";
import { expectedReportData } from "../../../../shared/chutes-bind.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const web = "http://127.0.0.1:4317";
const evidence = path.join(root, ".cursor/skills/verify-privacy-blind-router/evidence/chutes-fuse");
const mockFingerprint = "8e003bd515aff085064062554ce7f431ea05a6c87604e258e9b80af3a10f1832";
fs.mkdirSync(evidence, { recursive: true });

function fail(message) {
  console.error(`FAIL ${message}`);
  process.exitCode = 1;
  throw new Error(message);
}

function quoteFor(hex) {
  const quote = Buffer.alloc(700);
  if (hex) quote.set(Buffer.from(hex, "hex"), 48 + 520);
  return quote.toString("base64");
}

let mode = "shape";
let attestationFetches = 0;
let chatPosts = 0;

const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
page.on("request", (request) => {
  if (request.method() === "POST" && request.url().includes("/v1/chat/completions")) chatPosts += 1;
});

await page.route("**/v1/attestation", (route) => {
  attestationFetches += 1;
  return route.fulfill({
    status: 409,
    contentType: "application/json",
    body: JSON.stringify({ error: "chutes_channel" }),
  });
});
await page.route("**/v1/channel", (route) =>
  route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({
      provider: "chutes",
      channel: "chutes",
      model: "google/gemma-4-31B-turbo-TEE",
      chuteId: "",
      keyConfigured: false,
      stream: false,
    }),
  }),
);
await page.route("**/v1/chutes/verify", async (route) => {
  const posted = JSON.parse(route.request().postData() || "{}");
  const keys = ml_kem768.keygen();
  const pubkey = bytesToB64(keys.publicKey);
  const expected = await expectedReportData(String(posted.attestationNonce || ""), pubkey);
  const matching = mode === "shape";
  const body = {
    provider: "chutes",
    verified: false,
    reason: "no-verified-instance",
    model: "google/gemma-4-31B-turbo-TEE",
    chuteId: "9ecb73cc-909b-5334-9cd8-74985945cff5",
    confidentialCompute: true,
    attestationNonce: posted.attestationNonce,
    keyConfigured: false,
    stream: false,
    instances: [
      {
        instanceId: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        inFailedList: true,
        e2ePubkeyB64: pubkey,
        quoteB64: quoteFor(expected),
        dcapRan: true,
        dcapStatus: "UpToDate",
        debugDisabled: true,
        gpuRan: true,
        gpuOk: true,
        rsa: "passed",
        mrtd: "",
        reportDataHex: expected,
      },
      {
        instanceId: "11111111-2222-4333-8444-555555555555",
        inFailedList: false,
        e2ePubkeyB64: pubkey,
        quoteB64: quoteFor(matching ? expected : ""),
        dcapRan: matching ? false : true,
        dcapStatus: matching ? "not-run" : "UpToDate",
        debugDisabled: matching ? null : true,
        gpuRan: matching ? false : true,
        gpuOk: matching ? false : true,
        rsa: matching ? "absent" : "passed",
        mrtd: "",
        reportDataHex: expected,
      },
    ],
  };
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
});

try {
  await page.goto(web);
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "failed",
    null,
    { timeout: 15000 },
  );
  const badge = page.getByTestId("security-badge");
  const badgeText = await badge.innerText();
  if (!badgeText.includes("Circuit breaker open")) fail(`shape-valid fixture did not fuse: ${badgeText}`);
  if ((await badge.getAttribute("data-channel")) !== "chutes") fail("badge is not marked as the Chutes channel");
  if (await page.getByTestId("chat-input").isEnabled()) fail("question box stayed enabled");
  if (await page.getByTestId("send-button").isEnabled()) fail("send stayed enabled");
  if (attestationFetches !== 0) fail(`frontend fetched the demo attestation ${attestationFetches} time(s)`);
  await page.screenshot({ path: path.join(evidence, "fused.png") });
  await badge.click();
  await page.getByTestId("auditor-drawer").waitFor();
  const drawerText = await page.getByTestId("auditor-drawer").innerText();
  if (!drawerText.includes("Cryptographic attestation did not pass")) fail("drawer did not say attestation failed");
  if (drawerText.includes("GPU attestation passed") || drawerText.includes("cryptographic attestation passed")) fail("drawer claimed a cryptographic pass");
  if (drawerText.includes("mock-v1") || drawerText.includes("Demo stub") || drawerText.includes(mockFingerprint)) {
    fail("drawer presented the demo enclave as Chutes");
  }
  if (!drawerText.includes("Intel TDX") || !drawerText.includes("NVIDIA")) fail("drawer omitted TDX or GPU status");
  await page.screenshot({ path: path.join(evidence, "drawer.png") });
  fs.writeFileSync(path.join(evidence, "drawer.aria.txt"), `${await page.locator("body").ariaSnapshot()}\n`);
  await page.getByRole("button", { name: "Close" }).click();

  mode = "mismatch";
  await page.reload();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="security-badge"]')?.getAttribute("data-state") === "failed",
    null,
    { timeout: 15000 },
  );
  const mismatchText = await page.getByTestId("security-badge").innerText();
  if (!mismatchText.includes("Circuit breaker open")) fail("helper UpToDate claim with a bad binding lit or left the shield");
  if (await page.getByTestId("chat-input").isEnabled()) fail("question box enabled after a binding mismatch");
  await page.screenshot({ path: path.join(evidence, "fused-binding.png") });
  await page.getByTestId("security-badge").click();
  await page.getByTestId("auditor-drawer").waitFor();
  const mismatchDrawer = await page.getByTestId("auditor-drawer").innerText();
  if (mismatchDrawer.includes("GPU attestation passed") || mismatchDrawer.includes("cryptographic attestation passed") || mismatchDrawer.includes("mock-v1")) {
    fail("binding mismatch was described as a passed attestation");
  }
  if (!mismatchDrawer.includes("does not match") && !mismatchDrawer.includes("did not accept")) fail("drawer did not mention the rejected binding");
  await page.screenshot({ path: path.join(evidence, "drawer-binding.png") });
  if (chatPosts !== 0) fail(`fused Chutes page sent ${chatPosts} chat request(s)`);

  fs.writeFileSync(
    path.join(evidence, "summary.json"),
    `${JSON.stringify(
      {
        feature: "chutes-fail-closed",
        badgeFused: true,
        bindingMismatchFused: true,
        chatPosts,
        attestationFetches,
        liveInference: false,
        dcapExecuted: false,
        gpuExecuted: false,
        greenShieldFromFixture: false,
        stream: false,
      },
      null,
      2,
    )}\n`,
  );
  console.log(`evidence ${evidence}`);
} finally {
  await browser.close();
}
