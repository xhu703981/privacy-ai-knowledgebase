/**
 * 演示 / 真实推理的唯一开关。
 *
 * MOCK_MODE 优先于 Phala / NEAR / OpenAI 兼容适配器：
 *   true      这些适配器永远走演示存根，即使填了模型密钥也不出站。
 *   false     按 TEE_PROVIDER 调真实适配器；TEE_PROVIDER 为空或 mock 时，改走 openai-compatible。
 *   未设置    保持原有 TEE_PROVIDER 行为：mock 或空为存根，其余为对应适配器。
 *
 * TEE_PROVIDER=chutes 不走上面的存根。证明失败也不会改用演示飞地公钥。
 *
 * 密钥缺失或上游失败由 complete() 回退到存根，不在这里抛错。
 */

export function mockModeEnabled() {
  const raw = process.env.MOCK_MODE;
  if (raw == null || String(raw).trim() === "") return null;
  return /^(1|true|yes|on)$/i.test(String(raw).trim());
}

export function resolveInferenceMode() {
  const mock = mockModeEnabled();
  const provider = (process.env.TEE_PROVIDER || "mock").toLowerCase();
  if (mock === true) {
    return { kind: "stub", provider: "mock", reason: "MOCK_MODE=true" };
  }
  if (provider === "phala-redpill") {
    return { kind: "phala", provider: "phala-redpill" };
  }
  if (provider === "near-ai" || provider === "near") {
    return { kind: "near", provider: "near-ai" };
  }
  if (provider === "openai-compatible" || mock === false) {
    return { kind: "openai", provider: "openai-compatible" };
  }
  return { kind: "stub", provider: "mock", reason: "TEE_PROVIDER=mock" };
}

/** Chutes 是另一条通道。MOCK_MODE 不能把它改回演示飞地公钥。 */
export function isChutesProvider() {
  return (process.env.TEE_PROVIDER || "").trim().toLowerCase() === "chutes";
}

export function resolveChannel() {
  if (isChutesProvider()) {
    return {
      channel: "chutes",
      provider: "chutes",
      model: (process.env.CHUTES_MODEL || "Qwen/Qwen3.8-27B-TEE").trim(),
    };
  }
  const inference = resolveInferenceMode();
  return { channel: "enclave", provider: inference.provider, model: "", inference };
}
