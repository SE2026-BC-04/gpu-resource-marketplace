import { defineConfig } from "@playwright/test";

const baseURL = process.env.PHASE2_MANAGER_E2E_BASE_URL;
if (!baseURL) {
  throw new Error("PHASE2_MANAGER_E2E_BASE_URL must point to the disposable five-service frontend.");
}

export default defineConfig({
  testDir: "./e2e",
  testMatch: "phase2-manager-runtime.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 150_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  outputDir: ".playwright-results/phase2-manager",
  use: {
    baseURL,
    browserName: "chromium",
    headless: true,
    trace: "off",
    screenshot: "off",
  },
});
