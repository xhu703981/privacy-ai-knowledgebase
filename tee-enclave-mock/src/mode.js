/**
 * 演示 / 真实推理的唯一开关。
 *
 * MOCK_MODE 优先于 TEE_PROVIDER：
 *   true      永远走演示存根，即使填了模型密钥也不出站。
 *   false     按 TEE_PROVIDER 调真实适配器；TEE_PROVIDER 为空或 mock 时，改走 openai-compatible。
 *   未设置    保持原有 TEE_PROVIDER 行为：mock 或空为存根，其余为对应适配器。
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
