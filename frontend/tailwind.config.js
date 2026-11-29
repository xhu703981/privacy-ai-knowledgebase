import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));

/** @type {import('tailwindcss').Config} */
export default {
  content: [path.join(here, "index.html"), path.join(here, "src/**/*.{ts,tsx}")],
  theme: {
    extend: {
      colors: {
        ink: "#14241c",
        paper: "#f3f0e8",
        moss: "#12261f",
        fern: "#1c7a45",
        mist: "#d7e2db",
        copper: "#9a4e2a",
      },
      fontFamily: {
        sans: [
          "Noto Sans SC",
          "Noto Sans CJK SC",
          "Source Han Sans SC",
          "PingFang SC",
          "Microsoft YaHei",
          "sans-serif",
        ],
        mono: ["IBM Plex Mono", "ui-monospace", "SFMono-Regular", "monospace"],
      },
      boxShadow: {
        card: "0 16px 40px rgba(18, 38, 31, 0.08)",
      },
    },
  },
  plugins: [],
};
