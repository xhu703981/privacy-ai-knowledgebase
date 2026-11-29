/**
 * 推理适配器。换真实机密计算供应商时，只改 selectAdapter() 这一处的分支，
 * 或把 phalaRedpill / nearAi 的函数体换成供应商 SDK。
 *
 * 默认 mock：不发任何外网请求。
 * 未配置密钥时也必须能完成“解密 → 生成带标签的回答 → 再加密”。
 */

function asText(content) {
  if (typeof content === "string") return content;
  if (content == null) return "";
  return JSON.stringify(content);
}

/**
 * 本地存根。回答里会带回飞地刚刚解密出来的问题和片段，
 * 用来向客户证明：这些文字只在飞地内出现，盲路由日志里没有。
 * 开头的标签是故意写死的，避免把它误认为真实模型输出。
 */
export function localStub({ messages, reason }) {
  const user = [...messages].reverse().find((message) => message.role === "user");
  const context = messages
    .filter((message) => message.role !== "user")
    .map((message) => asText(message.content))
    .join("\n\n");
  const content = [
    "【本地存根推理 · 未调用外部大模型】",
    `原因：${reason}`,
    "",
    "以下文字只存在于飞地解密之后的内存里。盲路由的请求日志不应出现它们。",
    "",
    "—— 用户问题 ——",
    asText(user?.content),
    "",
    "—— 进入飞地的上下文（含浏览器检索片段）——",
    context || "（无）",
    "",
    "存根结论：混合加密链路已打通。若要改为真实模型，设置 TEE_PROVIDER=openai-compatible，并填写 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL。v1 仍然是 stream:false。",
  ].join("\n");
  return {
    content,
    model: "local-stub",
    provider: "local-stub",
    stub: true,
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
  });
  if (!response.ok) {
    // 不把上游响应体打进日志：有的供应商会回显提示词。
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
  };
}

/**
 * Phala RedPill 替换点。
 * 未同时配置 PHALA_BASE_URL 与 PHALA_API_KEY 时直接失败，不返回伪造的成功回答。
 * 两者都存在时，按 RedPill 公开的 OpenAI 兼容接口出站。这是 .env 明确要求调用时的唯一路径。
 */
export async function phalaRedpill({ messages, model }) {
  if (!process.env.PHALA_BASE_URL || !process.env.PHALA_API_KEY) {
    const error = new Error(
      "PHALA_REDPILL_NOT_WIRED：适配器只是占位。请同时设置 PHALA_BASE_URL 与 PHALA_API_KEY，或在 phalaRedpill() 中接入 Phala SDK。",
    );
    error.code = "PHALA_REDPILL_NOT_WIRED";
    throw error;
  }
  return openaiCompatibleCall({
    baseUrl: process.env.PHALA_BASE_URL,
    apiKey: process.env.PHALA_API_KEY,
    messages,
    model: process.env.PHALA_MODEL || model,
    provider: "phala-redpill",
  });
}

/**
 * NEAR AI Cloud 替换点。行为与 Phala 适配器相同：缺配置就失败，不假装已经调用。
 */
export async function nearAi({ messages, model }) {
  if (!process.env.NEAR_AI_BASE_URL || !process.env.NEAR_AI_API_KEY) {
    const error = new Error(
      "NEAR_AI_NOT_WIRED：适配器只是占位。请同时设置 NEAR_AI_BASE_URL 与 NEAR_AI_API_KEY，或在 nearAi() 中接入 NEAR AI Cloud。",
    );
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
  const provider = (process.env.TEE_PROVIDER || "mock").toLowerCase();
  const requestedModel = model || process.env.LLM_MODEL || "deepseek-chat";

  if (provider === "phala-redpill") return phalaRedpill({ messages, model: requestedModel });
  if (provider === "near-ai" || provider === "near") return nearAi({ messages, model: requestedModel });

  if (provider === "openai-compatible") {
    if (!process.env.LLM_API_KEY) {
      console.warn("[TEE][ADAPTER] TEE_PROVIDER=openai-compatible 但 LLM_API_KEY 为空，改用本地存根。");
      return localStub({ messages, reason: "LLM_API_KEY 未设置" });
    }
    return openaiCompatibleCall({
      baseUrl: process.env.LLM_BASE_URL || "https://api.deepseek.com/v1",
      apiKey: process.env.LLM_API_KEY,
      messages,
      model: requestedModel,
      provider: "openai-compatible",
    });
  }

  if (process.env.LLM_API_KEY) {
    console.log(
      "[TEE][ADAPTER] 发现了 LLM_API_KEY，但 TEE_PROVIDER 仍是 mock，所以不会调用外部模型。要真的调用，请把 TEE_PROVIDER 改成 openai-compatible。",
    );
  }
  return localStub({ messages, reason: "TEE_PROVIDER=mock（默认演示）" });
}
