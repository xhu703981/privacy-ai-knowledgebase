import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  root: path.resolve(__dirname),
  plugins: [react()],
  resolve: {
    alias: {
      "@protocol": path.resolve(__dirname, "../shared/protocol.js"),
      "@rag": path.resolve(__dirname, "../shared/rag.js"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 4317,
    strictPort: true,
    fs: {
      allow: [path.resolve(__dirname, "..")],
    },
  },
  preview: {
    host: "0.0.0.0",
    port: 4317,
    strictPort: true,
  },
});
