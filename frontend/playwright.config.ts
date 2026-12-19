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
    channel: process.env.PLAYWRIGHT_CHANNEL ?? "chrome",
    headless: true,
    colorScheme: "dark",
    locale: "zh-CN",
    permissions: ["clipboard-read", "clipboard-write"],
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
    },
  },
});
