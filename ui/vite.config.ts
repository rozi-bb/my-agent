import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Saat dev (`npm run dev`), semua panggilan API diteruskan ke FastAPI (`make server`).
// Browser melihat satu origin saja, jadi cookie login ikut terkirim tanpa CORS.
const api = process.env.API_URL ?? "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  // @langchain/core cukup besar (±215 KB gzip); satu file saja tidak masalah untuk app internal.
  build: { chunkSizeWarningLimit: 1000 },
  server: {
    port: 5173,
    proxy: {
      "/auth": api,
      "/threads": api,
      "/health": api,
    },
  },
});
