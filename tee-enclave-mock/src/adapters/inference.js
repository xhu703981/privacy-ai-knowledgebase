/**
 * 推理适配器。
 *
 * 默认演示存根不访问外网。MOCK_MODE=false 且密钥齐全时，才走 OpenAI 兼容、
 * Phala RedPill 或 NEAR AI Cloud。缺配置或上游失败都回退存根，并在结果里标明
 * calledUpstream=false，避免把回退说成真实调用。
 *
 * 文档片段来自浏览器已经封进密文的 messages。这里不另建一份明文知识库。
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
  const english = extractMarked(system, /--- passage \d+ \|/, /^[\s\S]*?---\s*/);
  const legacy = extractMarked(system, /【片段\d+｜/, /^[^】]*】\s*/);
  return [...english, ...legacy];
}

/**
 * 演示回答用业务口吻引用已经解密的片段，方便客户看见原文被还原。
 * 不写适配器名称、端口或“本地存根”字样；那些只出现在回执和核对抽屉。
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
    const error = new Error(`${provider} 缺少 base URL 或 API Key`);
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
    const error = new Error(`上游 ${provider} 返回 HTTP ${response.status}`);
    error.code = "UPSTREAM_HTTP_ERROR";
    throw error;
  }
  const json = await response.json();
  const content = json.choices?.[0]?.message?.content;
  if (typeof content !== "string" || content.length === 0) {
    const error = new Error(`上游 ${provider} 没有返回文本回答`);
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

/** Phala RedPill。默认基址是公开的 OpenAI 兼容入口，可用 PHALA_BASE_URL 改成 inference.phala.com。 */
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

/** NEAR AI Cloud。不猜测主机名：必须同时有 NEAR_AI_BASE_URL 和 NEAR_AI_API_KEY 才出站。 */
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
      return localStub({ messages, reason: "LLM_API_KEY 未设置", attempted: "openai-compatible" });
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
