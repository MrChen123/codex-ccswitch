import { defineConfig } from "vite";
import { fileURLToPath, URL } from "node:url";

const webRoot = fileURLToPath(new URL("./web/", import.meta.url));
const outputRoot = fileURLToPath(new URL("./dist/", import.meta.url));

export default defineConfig({
  root: webRoot,
  build: {
    outDir: outputRoot,
    emptyOutDir: true,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:17863",
      "/health": "http://127.0.0.1:17863",
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
  },
});
