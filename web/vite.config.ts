import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, the API runs on :8000 (make run) and Vite proxies to it, so cookies stay same-origin.
const api = process.env.TWIGGY_API ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": api,
      "/genie": api,
      "/mcp": api,
      "/health": api,
    },
  },
});
