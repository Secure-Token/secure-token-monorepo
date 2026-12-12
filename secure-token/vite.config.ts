/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// ST_API_TARGET lets the browser journeys (e2e/) point the dev proxy at an isolated test API.
const apiTarget = process.env.ST_API_TARGET ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  test: {
    include: ["src/**/*.test.{ts,tsx}"], // e2e/*.spec.ts belong to Playwright
  },
  server: {
    port: Number(process.env.ST_UI_PORT ?? 5173),
    strictPort: Boolean(process.env.ST_UI_PORT),
    proxy: {
      "/api": apiTarget,
    },
  },
});
