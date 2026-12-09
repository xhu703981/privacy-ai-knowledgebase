export type PublicConfig = {
  vaultUrl: string;
};

const fallback: PublicConfig = {
  vaultUrl: import.meta.env.VITE_VAULT_URL || "http://127.0.0.1:8642",
};

export async function loadConfig(): Promise<PublicConfig> {
  try {
    const response = await fetch("/config.json", { cache: "no-store" });
    if (!response.ok) return fallback;
    const json = (await response.json()) as Partial<PublicConfig>;
    return { vaultUrl: json.vaultUrl || fallback.vaultUrl };
  } catch {
    return fallback;
  }
}
