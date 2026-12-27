import { defineConfig } from "@playwright/test";

const PORT = process.env.QE_E2E_PORT ?? "8099";
const BASE_URL = process.env.QE_E2E_BASE_URL ?? `http://127.0.0.1:${PORT}`;
const CHANNEL = process.env.QE_E2E_CHANNEL ?? "chrome";
const PYTHON = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: 0,
  use: {
    baseURL: BASE_URL,
    channel: CHANNEL,
    trace: "retain-on-failure",
  },
  webServer: process.env.QE_E2E_BASE_URL
    ? undefined
    : {
        command: `${PYTHON} scripts/run_dashboard.py --host 127.0.0.1 --port ${PORT}`,
        cwd: "..",
        url: `${BASE_URL}/api/auth/status`,
        reuseExistingServer: false,
        timeout: 30_000,
      },
  projects: [
    {
      name: "desktop",
      use: { viewport: { width: 1440, height: 900 } },
    },
    {
      name: "mobile",
      use: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
    },
  ],
});
