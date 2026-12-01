/**
 * Inference adapters.
 *
 * The default demo stub does not leave the machine. OpenAI-compatible, Phala RedPill, and NEAR AI Cloud
 * run only when MOCK_MODE=false and the required keys are set. A missing configuration or a failed upstream
 * call falls back to the stub with calledUpstream=false, so a fallback is not reported as a real call.
 *
 * Passages come from the messages the browser already sealed. This process does not keep a second plaintext knowledge base.
 */
import { resolveInferenceMode } from "../mode.js";

function asText(content) {
  if (typeof content === "string") return content;
  if (content == null) return "";
  return JSON.stringify(content);
}

function extractMarked(system, pattern, strip) {
  return system
    .split(pattern)
    .slice(1)
    .map((part) => part.replace(strip, "").trim())
    .filter(Boolean);
}

function extractSnippets(messages) {
  const system = messages
    .filter((message) => message.role === "system")
    .map((message) => asText(message.content))
    .join("\n");
  return extractMarked(system, /--- passage \d+ \|/, /^[\s\S]*?---\s*/);
}

/**
 * The demo answer quotes the decrypted passages so the reader can see the source text restored.
 * Adapter names, ports, and the words "local stub" stay off this text. Those labels belong in the receipt and the audit drawer.
 */
export function localStub({ messages, reason, attempted = "" }) {
  const user = [...messages].reverse().find((message) => message.role === "user");
  const snippets = extractSnippets(messages);
  const question = asText(user?.content).trim();
  let content;
  if (snippets.length) {
    content = `From the company knowledge base:\n\n${snippets.join("\n\n")}`;
  } else if (question) {
    content = `The encrypted channel received your question.\n\n${question}\n\nNo knowledge-base passage matched. Unlock the vault and add a document to answer from the source text.`;
  } else {
    content = "The encrypted channel received the request. There is nothing to quote.";
  }
  return {
    content,
    model: "local-stub",
    provider: "local-stub",
    stub: true,
    calledUpstream: false,
    inferenceMode: "stub",
    attempted,
    fallbackReason: reason,
  };
}

async function openaiCompatibleCall({ baseUrl, apiKey, messages, model, provider }) {
  const root = String(baseUrl || "").replace(/\/$/, "");
  if (!root || !apiKey) {
    const error = new Error(`${provider} is missing a base URL or an API key`);
    error.code = "PROVIDER_NOT_CONFIGURED";
    throw error;
  }
  const url = root.endsWith("/chat/completions") ? root : `${root}/chat/completions`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      model,
      messages,
      stream: false,
    }),
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) {
    const error = new Error(`Upstream ${provider} returned HTTP ${response.status}`);
    error.code = "UPSTREAM_HTTP_ERROR";
    throw error;
  }
  const json = await response.json();
  const content = json.choices?.[0]?.message?.content;
  if (typeof content !== "string" || content.length === 0) {
    const error = new Error(`Upstream ${provider} did not return a text answer`);
    error.code = "UPSTREAM_EMPTY";
    throw error;
  }
  return {
    content,
    model: json.model || model,
    provider,
    stub: false,
    calledUpstream: true,
    inferenceMode: provider,
    attempted: "",
    fallbackReason: "",
  };
}

/** Phala RedPill. The default base is the public OpenAI-compatible endpoint. PHALA_BASE_URL can point at inference.phala.com. */
export async function phalaRedpill({ messages, model }) {
  const apiKey = process.env.PHALA_API_KEY || "";
  const baseUrl = process.env.PHALA_BASE_URL || (apiKey ? "https://api.redpill.ai/v1" : "");
  if (!baseUrl || !apiKey) {
    const error = new Error("PHALA_REDPILL_NOT_WIRED");
    error.code = "PHALA_REDPILL_NOT_WIRED";
    throw error;
  }
  return openaiCompatibleCall({
    baseUrl,
    apiKey,
    messages,
    model: process.env.PHALA_MODEL || model,
    provider: "phala-redpill",
  });
}

/** NEAR AI Cloud. The hostname is not guessed: both NEAR_AI_BASE_URL and NEAR_AI_API_KEY are required before any request. */
export async function nearAi({ messages, model }) {
  if (!process.env.NEAR_AI_BASE_URL || !process.env.NEAR_AI_API_KEY) {
    const error = new Error("NEAR_AI_NOT_WIRED");
    error.code = "NEAR_AI_NOT_WIRED";
    throw error;
  }
  return openaiCompatibleCall({
    baseUrl: process.env.NEAR_AI_BASE_URL,
    apiKey: process.env.NEAR_AI_API_KEY,
    messages,
    model: process.env.NEAR_AI_MODEL || model,
    provider: "near-ai",
  });
}

export async function complete({ messages, model }) {
  const mode = resolveInferenceMode();
  const requestedModel = model || process.env.LLM_MODEL || "deepseek-chat";
  try {
    if (mode.kind === "stub") {
      if (process.env.LLM_API_KEY || process.env.PHALA_API_KEY || process.env.NEAR_AI_API_KEY) {
        console.log(`[TEE][ADAPTER] A model key is set, but this is the demo stub (${mode.reason}). No external model was called.`);
      }
      return localStub({ messages, reason: mode.reason });
    }
    if (mode.kind === "phala") {
      return await phalaRedpill({ messages, model: requestedModel });
    }
    if (mode.kind === "near") {
      return await nearAi({ messages, model: requestedModel });
    }
    if (!process.env.LLM_API_KEY) {
      console.warn("[TEE][ADAPTER] LLM_API_KEY is not set. Fell back to the demo stub. No external model was called.");
      return localStub({ messages, reason: "LLM_API_KEY is not set", attempted: "openai-compatible" });
    }
    return await openaiCompatibleCall({
      baseUrl: process.env.LLM_BASE_URL || "https://api.deepseek.com/v1",
      apiKey: process.env.LLM_API_KEY,
      messages,
      model: requestedModel,
      provider: "openai-compatible",
    });
  } catch (error) {
    const code = error.code || "inference_failed";
    console.warn(`[TEE][ADAPTER] External inference was not reached code=${code}. Fell back to the demo stub. The upstream body was not logged.`);
    return localStub({
      messages,
      reason: code,
      attempted: mode.provider || mode.kind,
    });
  }
}
