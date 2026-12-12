import { defineConfig, devices } from "@playwright/test";
import { join } from "node:path";

// Browser journeys against an isolated, freshly seeded schema (e2e/serve.py) and the Vite dev server.
const API_PORT = 8765;
const UI_PORT = 5174;
const PYTHON = process.platform === "win32" ? join(".venv", "Scripts", "python.exe") : join(".venv", "bin", "python");

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${UI_PORT}`,
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
  },
  webServer: [
    {
      command: `"${PYTHON}" e2e/serve.py --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      env: {
        ST_ALLOWED_ORIGINS: `http://127.0.0.1:${UI_PORT},http://localhost:${UI_PORT}`,
        ST_REAUTH_WINDOW_SECONDS: "3", // so the step-up prompt is exercised; production keeps 300
      },
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "npx vite --host 127.0.0.1",
      url: `http://127.0.0.1:${UI_PORT}`,
      env: { ST_API_TARGET: `http://127.0.0.1:${API_PORT}`, ST_UI_PORT: String(UI_PORT) },
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
