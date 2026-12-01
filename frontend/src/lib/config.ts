export type PublicConfig = {
  routerUrl: string;
  teeUrl: string;
  vaultUrl: string;
  demoApiKey: string;
};

const fallback: PublicConfig = {
  routerUrl: import.meta.env.VITE_ROUTER_URL || "http://127.0.0.1:8640",
  teeUrl: import.meta.env.VITE_TEE_URL || "http://127.0.0.1:8641",
  vaultUrl: import.meta.env.VITE_VAULT_URL || "http://127.0.0.1:8642",
  demoApiKey: import.meta.env.VITE_DEMO_API_KEY || "sk-demo-blind-router",
};

export async function loadConfig(): Promise<PublicConfig> {
  try {
    const response = await fetch("/config.json", { cache: "no-store" });
    if (!response.ok) return fallback;
    const json = (await response.json()) as Partial<PublicConfig>;
    return {
      routerUrl: json.routerUrl || fallback.routerUrl,
      teeUrl: json.teeUrl || fallback.teeUrl,
      vaultUrl: json.vaultUrl || fallback.vaultUrl,
      demoApiKey: json.demoApiKey || fallback.demoApiKey,
    };
  } catch {
    return fallback;
  }
}
