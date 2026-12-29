declare global {
  interface Window {
    __GPU_MARKETPLACE_CONFIG__?: {
      apiBaseUrl?: string;
      walletTestChainId?: number;
      walletPaymentTestEnabled?: boolean;
      localDemoAccountsEnabled?: boolean;
    };
  }
}

const configuredApiUrl =
  window.__GPU_MARKETPLACE_CONFIG__?.apiBaseUrl ||
  import.meta.env.VITE_API_BASE_URL ||
  "http://localhost:8000";
const apiUrl = new URL(configuredApiUrl);

if (!["http:", "https:"].includes(apiUrl.protocol) || apiUrl.username || apiUrl.password) {
  throw new Error("VITE_API_BASE_URL must be an HTTP(S) URL without credentials");
}

const walletTestChainId = window.__GPU_MARKETPLACE_CONFIG__?.walletTestChainId;

export const config = {
  apiBaseUrl: apiUrl.toString().replace(/\/$/, ""),
  walletTestChainId: walletTestChainId === 31337 ? 31337 : null,
  walletPaymentTestEnabled: window.__GPU_MARKETPLACE_CONFIG__?.walletPaymentTestEnabled === true
    && walletTestChainId === 31337,
  localDemoAccountsEnabled: window.__GPU_MARKETPLACE_CONFIG__?.localDemoAccountsEnabled === true,
};
