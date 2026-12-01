/**
 * The single switch between the demo stub and a real adapter.
 *
 * MOCK_MODE wins over Phala, NEAR, and the OpenAI-compatible adapter:
 *   true      those adapters stay on the demo stub, even if a model key is set.
 *   false     call the adapter named by TEE_PROVIDER. An empty or mock provider uses openai-compatible.
 *   unset     keep the original TEE_PROVIDER behavior: mock or empty is the stub, anything else is that adapter.
 *
 * TEE_PROVIDER=chutes does not use the stub above. A failed attestation does not fall back to the demo enclave public key.
 *
 * A missing key or a failed upstream call falls back inside complete(). This file does not throw for that.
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

/** Chutes is a separate channel. MOCK_MODE must not switch it back to the demo enclave public key. */
export function isChutesProvider() {
  return (process.env.TEE_PROVIDER || "").trim().toLowerCase() === "chutes";
}

export function resolveChannel() {
  if (isChutesProvider()) {
    return {
      channel: "chutes",
      provider: "chutes",
      model: (process.env.CHUTES_MODEL || "google/gemma-4-31B-turbo-TEE").trim(),
    };
  }
  const inference = resolveInferenceMode();
  return { channel: "enclave", provider: inference.provider, model: "", inference };
}
