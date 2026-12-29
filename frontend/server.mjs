import { createServer } from "node:http";
import { createReadStream, promises as fs } from "node:fs";
import { extname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("./dist", import.meta.url)));
const indexFile = resolve(root, "index.html");
const port = Number(process.env.PORT || 5173);
const configuredApiBaseUrl =
  process.env.GPU_MARKETPLACE_PUBLIC_API_URL ||
  process.env.VITE_API_BASE_URL ||
  "http://localhost:8000";
const apiBaseUrl = new URL(configuredApiBaseUrl);
if (!["http:", "https:"].includes(apiBaseUrl.protocol) || apiBaseUrl.username || apiBaseUrl.password) {
  throw new Error("GPU_MARKETPLACE_PUBLIC_API_URL must be an HTTP(S) URL without credentials");
}
const walletTestChainId = process.env.GPU_MARKETPLACE_WALLET_TEST_CHAIN_ID;
if (walletTestChainId && walletTestChainId !== "31337") {
  throw new Error("GPU_MARKETPLACE_WALLET_TEST_CHAIN_ID must be local Anvil chain id 31337");
}
const walletPaymentTest = process.env.GPU_MARKETPLACE_WALLET_PAYMENT_TEST_PROFILE;
if (walletPaymentTest && walletPaymentTest !== "1") {
  throw new Error("GPU_MARKETPLACE_WALLET_PAYMENT_TEST_PROFILE must be 1 when enabled");
}
const localDemoAccounts = process.env.GPU_MARKETPLACE_LOCAL_DEMO_ACCOUNTS_TEST_PROFILE;
if (localDemoAccounts && localDemoAccounts !== "1") {
  throw new Error("GPU_MARKETPLACE_LOCAL_DEMO_ACCOUNTS_TEST_PROFILE must be 1 when enabled");
}
const contentTypes = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
};

const server = createServer(async (request, response) => {
  if (request.method !== "GET" && request.method !== "HEAD") {
    response.writeHead(405, { Allow: "GET, HEAD" }).end();
    return;
  }

  let pathname;
  try {
    pathname = decodeURIComponent(new URL(request.url || "/", "http://localhost").pathname);
  } catch {
    response.writeHead(400).end();
    return;
  }

  if (pathname === "/runtime-config.js") {
    const runtimeConfig = { apiBaseUrl: apiBaseUrl.toString().replace(/\/$/, "") };
    if (walletTestChainId === "31337") runtimeConfig.walletTestChainId = 31337;
    if (walletPaymentTest === "1" && walletTestChainId === "31337") {
      runtimeConfig.walletPaymentTestEnabled = true;
    }
    if (localDemoAccounts === "1") runtimeConfig.localDemoAccountsEnabled = true;
    const entries = Object.entries(runtimeConfig).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join(", ");
    const body = `window.__GPU_MARKETPLACE_CONFIG__ = Object.freeze({ ${entries} });\n`;
    response.writeHead(200, {
      "Cache-Control": "no-store",
      "Content-Length": Buffer.byteLength(body),
      "Content-Type": "text/javascript; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
    });
    if (request.method === "HEAD") response.end();
    else response.end(body);
    return;
  }

  let file = resolve(root, `.${pathname}`);
  if (file !== root && !file.startsWith(`${root}${sep}`)) {
    response.writeHead(404).end();
    return;
  }

  try {
    const info = await fs.stat(file);
    if (info.isDirectory()) file = resolve(file, "index.html");
  } catch {
    // Client-side routes fall back to the built entry point. Missing assets remain 404.
    if (extname(pathname)) {
      response.writeHead(404).end();
      return;
    }
    file = indexFile;
  }

  try {
    const info = await fs.stat(file);
    response.writeHead(200, {
      "Content-Length": info.size,
      "Content-Type": contentTypes[extname(file)] || "application/octet-stream",
      "X-Content-Type-Options": "nosniff",
    });
    if (request.method === "HEAD") response.end();
    else createReadStream(file).pipe(response);
  } catch {
    response.writeHead(404).end();
  }
});

server.listen(port, "0.0.0.0");
