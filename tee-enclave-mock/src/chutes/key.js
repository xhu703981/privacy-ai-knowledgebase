/**
 * The Chutes API key stays on port 8641.
 * Read it from the environment, or from the first non-empty line of CHUTES_KEY_DIR/api-key. Never print the key.
 */
import fs from "node:fs";
import path from "node:path";

export function loadChutesKey() {
  const fromEnv = String(process.env.CHUTES_API_KEY || "").trim();
  if (fromEnv) return fromEnv.split(/\s+/)[0];
  const dir = String(process.env.CHUTES_KEY_DIR || "").trim();
  if (!dir) return "";
  try {
    const text = fs.readFileSync(path.join(dir, "api-key"), "utf8");
    const line = text
      .split(/\r?\n/)
      .map((item) => item.trim())
      .find(Boolean);
    return line || "";
  } catch {
    return "";
  }
}

export function chutesKeyConfigured() {
  return Boolean(loadChutesKey());
}
