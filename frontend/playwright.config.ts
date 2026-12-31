import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { defineConfig } from "@playwright/test";

const port = Number(process.env.E2E_PORT ?? "8231");
const baseURL = `http://127.0.0.1:${port}`;
const localPython =
  process.platform === "win32"
    ? resolve("../.venv/Scripts/python.exe")
    : resolve("../.venv/bin/python");
const python = process.env.PYTHON ?? (existsSync(localPython) ? localPython : "python");
const dataDir = process.env.E2E_DATA_DIR ?? join(tmpdir(), "bookfriend-e2e-data");
const requestedBrowser = (
  process.env.PLAYWRIGHT_BROWSER ?? (process.env.PLAYWRIGHT_CHANNEL ? "chromium" : "chrome")
).toLowerCase();
const browserUse =
  requestedBrowser === "firefox" || requestedBrowser === "webkit"
    ? { browserName: requestedBrowser as "firefox" | "webkit" }
    : {
        channel:
          requestedBrowser === "chrome" ? "chrome" : (process.env.PLAYWRIGHT_CHANNEL ?? "chromium"),
      };
const clipboardPermissions =
  requestedBrowser === "firefox" || requestedBrowser === "webkit"
    ? []
    : (["clipboard-read", "clipboard-write"] as const);

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: {
    timeout: 8_000,
  },
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]],
  outputDir: "test-results",
  use: {
    baseURL,
    ...browserUse,
    headless: true,
    colorScheme: "dark",
    locale: "zh-CN",
    permissions: [...clipboardPermissions],
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  webServer: {
    command: `${python} e2e/fixture_server.py`,
    url: `${baseURL}/api/health`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: {
      E2E_PORT: String(port),
      PYTHONUTF8: "1",
      E2E_DATA_DIR: dataDir,
      E2E_CLOUD: process.env.E2E_CLOUD ?? "0",
    },
  },
});
