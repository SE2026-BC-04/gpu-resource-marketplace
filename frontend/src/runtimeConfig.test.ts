import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { once } from "node:events";
import { afterEach, describe, expect, it } from "vitest";

let server: ReturnType<typeof spawn> | undefined;
afterEach(() => { server?.kill(); server = undefined; });

async function runtimeConfig(extra: Record<string, string> = {}) {
  const probe = createServer();
  probe.listen(0, "127.0.0.1");
  await once(probe, "listening");
  const address = probe.address();
  if (!address || typeof address === "string") throw new Error("No test port");
  const port = address.port;
  await new Promise<void>((resolve, reject) => probe.close((error) => error ? reject(error) : resolve()));
  server = spawn(process.execPath, ["server.mjs"], {
    env: {
      ...process.env,
      PORT: String(port),
      GPU_MARKETPLACE_PUBLIC_API_URL: "http://127.0.0.1:28000",
      GPU_MARKETPLACE_WALLET_TEST_CHAIN_ID: "",
      GPU_MARKETPLACE_WALLET_PAYMENT_TEST_PROFILE: "",
      GPU_MARKETPLACE_LOCAL_DEMO_ACCOUNTS_TEST_PROFILE: "",
      ...extra,
    },
    stdio: "ignore",
  });
  for (let attempt = 0; attempt < 60; attempt++) {
    try { return await fetch(`http://127.0.0.1:${port}/runtime-config.js`); }
    catch { await new Promise((resolve) => setTimeout(resolve, 50)); }
  }
  throw new Error("Frontend server failed to start");
}

describe("frontend runtime configuration", () => {
  it("preserves the no-store Compose response", async () => {
    const response = await runtimeConfig();
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(await response.text()).toBe(
      'window.__GPU_MARKETPLACE_CONFIG__ = Object.freeze({ apiBaseUrl: "http://127.0.0.1:28000" });\n',
    );
  });

  it("exposes local demo flags when explicitly enabled", async () => {
    const response = await runtimeConfig({
      GPU_MARKETPLACE_WALLET_TEST_CHAIN_ID: "31337",
      GPU_MARKETPLACE_WALLET_PAYMENT_TEST_PROFILE: "1",
      GPU_MARKETPLACE_LOCAL_DEMO_ACCOUNTS_TEST_PROFILE: "1",
    });
    expect(await response.text()).toBe(
      'window.__GPU_MARKETPLACE_CONFIG__ = Object.freeze({ apiBaseUrl: "http://127.0.0.1:28000", walletTestChainId: 31337, walletPaymentTestEnabled: true, localDemoAccountsEnabled: true });\n',
    );
  });
});
