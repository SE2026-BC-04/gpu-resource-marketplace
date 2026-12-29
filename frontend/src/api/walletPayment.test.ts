import { describe, expect, it, vi } from "vitest";

import type { AuthorizedFetch } from "./authorizedFetch";
import type { Eip1193Provider } from "./wallet";
import {
  getLocalWalletProvider, observeWalletChain, payLocalEscrow, readLocalWalletOverview,
  switchToAnvilLocal, walletChainLabel,
} from "./walletPayment";

const payer = "0x" + "11".repeat(20);
const token = "0x" + "22".repeat(20);
const escrow = "0x" + "33".repeat(20);
const approvalHash = "0x" + "aa".repeat(32);
const fundHash = "0x" + "bb".repeat(32);
const id = "00000000-0000-4000-8000-000000000001";
const intent = { listing_id: id, gpu_count: 1, duration_seconds: 120, idempotency_key: id };
const quote = {
  chain_id: 31337, payer, token_contract: token, escrow_contract: escrow,
  amount_base_units: "10", escrow_id: fundHash, provider_ref: approvalHash,
  provider_version: 1, payee: "0x" + "44".repeat(20), expires_at: 2_000_000_000,
  fund_calldata: "0x12345678",
};

function paymentApi(mode: "normal" | "stale" | "unavailable" | "insufficient" = "normal") {
  let nextNonce = 6;
  return vi.fn<AuthorizedFetch>(async (path) => {
    const [route, query] = path.split("?");
    switch (route) {
      case "/api/v1/wallet/bindings/current":
        return Response.json({ binding_id: id, version: 1, address: payer, chain_id: 31337 });
      case "/api/test-profile/wallet-payment/quote":
        return Response.json(quote);
      case "/api/test-profile/wallet-payment/chain-status": {
        if (mode === "unavailable") return new Response(null, { status: 503 });
        const hash = new URLSearchParams(query).get("tx_hash");
        if (hash && mode === "normal") nextNonce++;
        return Response.json({
          payer,
          latest_nonce: "0x" + nextNonce.toString(16),
          pending_nonce: "0x" + nextNonce.toString(16),
          balance_base_units: hash ? null : mode === "insufficient" ? "9" : "10",
          transaction_state: hash ? (mode === "stale" ? "pending" : "confirmed") : "unknown",
          transaction_nonce: hash && mode === "stale" ? "0x21" : null,
        });
      }
      case "/api/test-profile/wallet-payment/submit":
        return Response.json({
          id, ...intent, worker_id: id, status: "QUEUED", failure_reason: null, submitted_at: "2026-12-26T00:00:00Z",
        });
      default:
        throw new Error("Unexpected API path: " + path);
    }
  });
}

function wallet() {
  const sent: unknown[] = [];
  const provider: Eip1193Provider = {
    async request({ method, params }) {
      switch (method) {
        case "eth_chainId":
          return "0x7a69";
        case "eth_requestAccounts":
        case "eth_accounts":
          return [payer];
        case "eth_call":
          return "0x" + "0".repeat(64);
        case "eth_sendTransaction":
          sent.push(params?.[0]);
          return sent.length === 1 ? approvalHash : fundHash;
        default:
          throw new Error("The wallet must not be used to poll Anvil: " + method);
      }
    },
  };
  return { provider, sent };
}

describe("local payment nonce", () => {
  it("reads a fresh nonce from the demo API after approval and before funding the rental", async () => {
    const { provider, sent } = wallet();
    const send = paymentApi();

    await expect(payLocalEscrow({ provider, send, intent })).resolves.toMatchObject({
      approvalTransactionHash: approvalHash, fundTransactionHash: fundHash, job: { id },
    });
    expect(sent).toEqual([
      expect.objectContaining({ to: token, nonce: "0x6" }),
      expect.objectContaining({ to: escrow, nonce: "0x7" }),
    ]);
    expect(send).toHaveBeenCalledWith(expect.stringContaining(`?tx_hash=${fundHash}`), expect.anything());
    expect(send).toHaveBeenLastCalledWith("/api/test-profile/wallet-payment/submit", expect.anything());
  });

  it("reports a nonce overridden by the wallet without funding or creating a rental", async () => {
    const { provider, sent } = wallet();
    const send = paymentApi("stale");

    await expect(payLocalEscrow({ provider, send, intent, waitTimeoutMs: 500 })).rejects.toMatchObject({
      message: expect.stringContaining("33 nhưng Anvil đang chờ 6"),
      outcomeUnknown: true,
    });
    expect(sent).toEqual([expect.objectContaining({ to: token, nonce: "0x6" })]);
    expect(send).not.toHaveBeenCalledWith("/api/test-profile/wallet-payment/submit", expect.anything());
  });

  it("sends nothing when the balance cannot cover the quote", async () => {
    const { provider, sent } = wallet();

    await expect(payLocalEscrow({ provider, send: paymentApi("insufficient"), intent })).rejects.toMatchObject({
      message: expect.stringContaining("Số dư FXTC không đủ"),
      outcomeUnknown: false,
    });
    expect(sent).toEqual([]);
  });

  it("sends nothing if the demo chain status is unavailable", async () => {
    const { provider, sent } = wallet();
    const send = paymentApi("unavailable");

    await expect(payLocalEscrow({ provider, send, intent })).rejects.toMatchObject({
      message: expect.stringContaining("Chưa gửi giao dịch."),
      outcomeUnknown: false,
    });
    expect(sent).toEqual([]);
  });
});

describe("local wallet overview", () => {
  it("reads account-bound FXTC balance through the existing API", async () => {
    const send = vi.fn<AuthorizedFetch>().mockResolvedValue(Response.json({
      payer, balance_base_units: "83750000000000000000",
    }));
    await expect(readLocalWalletOverview(send, new AbortController().signal)).resolves.toEqual({
      address: payer, balanceBaseUnits: "83750000000000000000",
    });
    expect(send).toHaveBeenCalledWith("/api/test-profile/wallet-payment/chain-status", {
      method: "GET", signal: expect.any(AbortSignal),
    });
  });

  it("treats only the unbound response as unlinked and rejects malformed balances", async () => {
    const send = vi.fn<AuthorizedFetch>()
      .mockResolvedValueOnce(new Response(null, { status: 409 }))
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(Response.json({ payer, balance_base_units: "invalid" }));
    const signal = new AbortController().signal;
    await expect(readLocalWalletOverview(send, signal)).resolves.toBeNull();
    await expect(readLocalWalletOverview(send, signal)).rejects.toThrow("Không tải được số dư");
    await expect(readLocalWalletOverview(send, signal)).rejects.toThrow("Số dư FXTC không hợp lệ");
  });
});

describe("local wallet network display", () => {
  it("uses the same announced MetaMask provider on the panel and checkout", () => {
    const { provider } = wallet();
    const announce = () => window.dispatchEvent(new CustomEvent("eip6963:announceProvider", {
      detail: { info: { rdns: "io.metamask" }, provider },
    }));
    window.addEventListener("eip6963:requestProvider", announce);
    try {
      expect(getLocalWalletProvider()).toBe(provider);
    } finally {
      window.removeEventListener("eip6963:requestProvider", announce);
    }
    expect(getLocalWalletProvider()).toBe(provider);
  });

  it("keeps the latest chain event when an older read finishes late and cleans up listeners", async () => {
    let complete!: (chain: string) => void;
    const pending = new Promise<string>((resolve) => { complete = resolve; });
    const provider = {
      request: vi.fn().mockReturnValueOnce(pending).mockResolvedValue("0x7a69"),
      on: vi.fn(), removeListener: vi.fn(),
    };
    const update = vi.fn();
    const stop = observeWalletChain(provider, update);
    const changed = provider.on.mock.calls[0][1];
    changed("0x1");
    complete("0x7a69");
    await pending;
    await Promise.resolve();
    expect(update.mock.calls).toEqual([["0x1"]]);
    expect(walletChainLabel("0x1")).toBe("Chain ID 1");
    window.dispatchEvent(new Event("focus"));
    await vi.waitFor(() => expect(update).toHaveBeenLastCalledWith("0x7a69"));
    expect(walletChainLabel("0x7a69")).toBe("Anvil local (31337)");
    stop();
    expect(provider.removeListener).toHaveBeenCalledWith("chainChanged", changed);
    window.dispatchEvent(new Event("focus"));
    expect(provider.request).toHaveBeenCalledTimes(2);
  });
});

describe("Anvil local network", () => {
  const localChain = { chainId: "0x7a69" };

  it("does not ask the wallet to switch when Anvil is already selected", async () => {
    const request = vi.fn<Eip1193Provider["request"]>().mockResolvedValueOnce("0x7A69");
    await expect(switchToAnvilLocal({ request })).resolves.toBeUndefined();
    expect(request.mock.calls).toEqual([[{ method: "eth_chainId" }]]);
  });

  it("requests a network switch and verifies the current network without sending a transaction", async () => {
    const request = vi.fn<Eip1193Provider["request"]>()
      .mockResolvedValueOnce("0x1").mockResolvedValueOnce(null).mockResolvedValueOnce("0x7a69");
    await expect(switchToAnvilLocal({ request })).resolves.toBeUndefined();
    expect(request.mock.calls).toEqual([
      [{ method: "eth_chainId" }],
      [{ method: "wallet_switchEthereumChain", params: [localChain] }],
      [{ method: "eth_chainId" }],
    ]);
  });

  it("accepts a fresh matching chain ID after a wallet 4902 instead of trying to add a duplicate", async () => {
    const request = vi.fn<Eip1193Provider["request"]>()
      .mockResolvedValueOnce("0x1").mockRejectedValueOnce({ code: 4902 }).mockResolvedValueOnce("0x7a69");
    await expect(switchToAnvilLocal({ request })).resolves.toBeUndefined();
    expect(request.mock.calls.map(([call]) => call.method)).toEqual([
      "eth_chainId", "wallet_switchEthereumChain", "eth_chainId",
    ]);
  });

  it("adds only the loopback Anvil RPC and switches if adding it did not select it", async () => {
    const request = vi.fn<Eip1193Provider["request"]>()
      .mockResolvedValueOnce("0x1").mockRejectedValueOnce({ code: 4902 }).mockResolvedValueOnce("0x1")
      .mockResolvedValueOnce(null).mockResolvedValueOnce("0x1")
      .mockResolvedValueOnce(null).mockResolvedValueOnce("0x7a69");
    await expect(switchToAnvilLocal({ request })).resolves.toBeUndefined();
    expect(request.mock.calls[3][0]).toEqual({
      method: "wallet_addEthereumChain",
      params: [{
        ...localChain, chainName: "Anvil local",
        nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
        rpcUrls: ["http://127.0.0.1:28545"],
      }],
    });
    expect(request.mock.calls.map(([call]) => call.method)).toEqual([
      "eth_chainId", "wallet_switchEthereumChain", "eth_chainId", "wallet_addEthereumChain",
      "eth_chainId", "wallet_switchEthereumChain", "eth_chainId",
    ]);
  });

  it.each([
    [4001, "Bạn đã hủy"],
    [-32002, "yêu cầu chờ"],
  ])("handles MetaMask error %s without proceeding", async (code, message) => {
    const request = vi.fn<Eip1193Provider["request"]>().mockResolvedValueOnce("0x1").mockRejectedValueOnce({ code });
    await expect(switchToAnvilLocal({ request })).rejects.toThrow(message);
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("rejects a switch when the wallet still reports a different network", async () => {
    const request = vi.fn<Eip1193Provider["request"]>()
      .mockResolvedValueOnce("0x1").mockResolvedValueOnce(null).mockResolvedValueOnce("0x1");
    await expect(switchToAnvilLocal({ request })).rejects.toThrow("Ví chưa báo đã chuyển");
  });
  it("keeps existing wallet permission and restores Anvil once if the network drifts during the quote", async () => {
    const { provider, sent } = wallet();
    const send = paymentApi();
    let selectedChain = "0x7a69";
    let chainReads = 0;
    const request = vi.fn<Eip1193Provider["request"]>(async (args) => {
      if (args.method === "eth_requestAccounts") {
        selectedChain = "0x1";
      }
      if (args.method === "eth_chainId") {
        if (++chainReads === 2) selectedChain = "0x1";
        return selectedChain;
      }
      if (args.method === "wallet_switchEthereumChain") {
        expect(args.params).toEqual([localChain]);
        expect(sent).toEqual([]);
        selectedChain = "0x7a69";
        return null;
      }
      return provider.request(args);
    });

    await expect(payLocalEscrow({ provider: { request }, send, intent })).resolves.toMatchObject({
      fundTransactionHash: fundHash, job: { id },
    });
    expect(request.mock.calls.filter(([args]) => args.method === "eth_requestAccounts")).toHaveLength(0);
    expect(request.mock.calls.filter(([args]) => args.method === "wallet_switchEthereumChain")).toHaveLength(1);
    expect(send.mock.calls.filter(([path]) => path.endsWith("/quote"))).toHaveLength(2);
    expect(sent).toHaveLength(2);
  });

  it("asks to switch before quoting if the site starts on a different network", async () => {
    const { provider, sent } = wallet();
    const send = paymentApi();
    let selectedChain = "0x1";
    const request = vi.fn<Eip1193Provider["request"]>(async (args) => {
      if (args.method === "eth_chainId") return selectedChain;
      if (args.method === "wallet_switchEthereumChain") {
        expect(send.mock.calls.some(([path]) => path.endsWith("/quote"))).toBe(false);
        expect(sent).toEqual([]);
        selectedChain = "0x7a69";
        return null;
      }
      return provider.request(args);
    });

    await expect(payLocalEscrow({ provider: { request }, send, intent })).resolves.toMatchObject({
      fundTransactionHash: fundHash, job: { id },
    });
    expect(request.mock.calls.filter(([args]) => args.method === "wallet_switchEthereumChain")).toHaveLength(1);
    expect(send.mock.calls.filter(([path]) => path.endsWith("/quote"))).toHaveLength(1);
  });

  it.each(["allowance", "nonce"])("restores Anvil once after the %s check, before the first send", async (stage) => {
    const { provider, sent } = wallet();
    const api = paymentApi();
    let chain = "0x7a69";
    let switches = 0;
    let quotes = 0;
    const send: AuthorizedFetch = async (path, options) => {
      if (path.endsWith("/quote")) quotes++;
      if (stage === "nonce" && path.endsWith("/chain-status") && !switches) chain = "0x1";
      return api(path, options);
    };
    const request: Eip1193Provider["request"] = async (args) => {
      if (args.method === "eth_chainId") return chain;
      if (args.method === "wallet_switchEthereumChain") {
        expect(sent).toEqual([]);
        switches++;
        chain = "0x7a69";
        return null;
      }
      if (args.method === "eth_call" && stage === "allowance" && !switches) chain = "0x1";
      return provider.request(args);
    };

    await expect(payLocalEscrow({ provider: { request }, send, intent })).resolves.toMatchObject({ job: { id } });
    expect(switches).toBe(1);
    expect(quotes).toBe(2);
    expect(sent).toEqual([
      expect.objectContaining({ to: token, chainId: "0x7a69" }),
      expect.objectContaining({ to: escrow, chainId: "0x7a69" }),
    ]);
  });

  it("stops on repeated network drift before signing", async () => {
    const { provider, sent } = wallet();
    let chain = "0x7a69";
    let switches = 0;
    const request: Eip1193Provider["request"] = async (args) => {
      if (args.method === "eth_chainId") return chain;
      if (args.method === "eth_call") chain = "0x1";
      if (args.method === "wallet_switchEthereumChain") {
        switches++;
        chain = "0x7a69";
        return null;
      }
      return provider.request(args);
    };
    await expect(payLocalEscrow({ provider: { request }, send: paymentApi(), intent })).rejects.toMatchObject({
      message: expect.stringContaining("Chưa gửi giao dịch"), outcomeUnknown: false,
    });
    expect(switches).toBe(1);
    expect(sent).toEqual([]);
  });

  it("never restarts payment after an ambiguous send", async () => {
    const { provider } = wallet();
    const request = vi.fn<Eip1193Provider["request"]>(async (args) => {
      if (args.method === "eth_sendTransaction") throw new Error("disconnected");
      return provider.request(args);
    });
    await expect(payLocalEscrow({ provider: { request }, send: paymentApi(), intent })).rejects.toMatchObject({
      outcomeUnknown: true,
    });
    expect(request.mock.calls.filter(([args]) => args.method === "eth_sendTransaction")).toHaveLength(1);
    expect(request.mock.calls.some(([args]) => args.method === "wallet_switchEthereumChain")).toBe(false);
  });

  it("honors a confirmed approval and does not fund when the wallet changes networks afterward", async () => {
    const { provider, sent } = wallet();
    const switchingProvider: Eip1193Provider = {
      request: (args) => args.method === "eth_chainId" && sent.length > 0
        ? Promise.resolve("0x1")
        : provider.request(args),
    };
    const send = paymentApi();

    await expect(payLocalEscrow({ provider: switchingProvider, send, intent })).rejects.toMatchObject({
      message: expect.stringContaining("Đã cấp quyền dùng FXTC, chưa chuyển tiền vào escrow"),
      outcomeUnknown: false,
    });
    expect(sent).toEqual([expect.objectContaining({ to: token, nonce: "0x6" })]);
    expect(send).toHaveBeenCalledWith(expect.stringContaining(`?tx_hash=${approvalHash}`), expect.anything());
    expect(send).not.toHaveBeenCalledWith("/api/test-profile/wallet-payment/submit", expect.anything());
  });
  it("sends nothing if the wallet changes networks while the quote is loading", async () => {
    const { provider, sent } = wallet();
    let chainReads = 0;
    const changingProvider: Eip1193Provider = {
      request: (args) => args.method === "eth_chainId" && ++chainReads > 1
        ? Promise.resolve("0x1")
        : provider.request(args),
    };
    const send = paymentApi();
    await expect(payLocalEscrow({ provider: changingProvider, send, intent })).rejects.toMatchObject({
      message: expect.stringContaining("Chưa gửi giao dịch"),
      outcomeUnknown: false,
    });
    expect(sent).toEqual([]);
    expect(send).toHaveBeenCalledTimes(2);
  });
});