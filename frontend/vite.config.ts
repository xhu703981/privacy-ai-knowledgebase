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
      "@chutes-bind": path.resolve(__dirname, "../shared/chutes-bind.js"),
      "@chutes-e2ee": path.resolve(__dirname, "../shared/chutes-e2ee.js"),
      // shared/ sits outside frontend/, so the production build resolves the browser crypto libraries from here.
      "@noble/ciphers/": `${path.resolve(__dirname, "node_modules/@noble/ciphers")}/`,
      "@noble/post-quantum/": `${path.resolve(__dirname, "node_modules/@noble/post-quantum")}/`,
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
