import { describe, expect, it, vi } from "vitest";

import { AuthApiError } from "./auth";
import type { AuthorizedFetch } from "./authorizedFetch";
import { createWalletAdapter, WalletAdapterError } from "./wallet";
import type { Eip1193Provider } from "./wallet";
import type {
  WalletChallengeResponse,
  WalletCurrentBindingResponse,
  WalletErrorCode,
  WalletProofRequest,
  WalletProofResponse,
} from "./wallet.types";

// Public Anvil test address and the signature of vectors/siwe.json S-001 (format only: the adapter never verifies).
const ADDRESS = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8";
const SIGNATURE =
  "0x026e383525a336da57acfff78ebb05454a3c62acbe323c0a25971722210ca2625febdee9f749f9428ff111ee7191e82eca9fb6729ec5e64664cd43597995c28a1c";
const CHALLENGE_ID = "11111111-1111-4111-8111-111111111111";
const REQUEST_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const CHAIN_ID = 31337;
const NOW = Date.parse("2030-01-01T00:00:00Z");

// The layout of siwe_v1.siwe_message, with line feeds and a trailing line without one.
function serverMessage(overrides: { address?: string; chain?: number; requestId?: string } = {}): string {
  return [
    "app.example.test wants you to sign in with your Ethereum account:",
    overrides.address ?? ADDRESS,
    "",
    "Link this wallet to your Foxism account. Purpose: BIND. This signature does not approve any payment.",
    "",
    "URI: https://app.example.test/wallet",
    "Version: 1",
    `Chain ID: ${overrides.chain ?? CHAIN_ID}`,
    "Nonce: 0123456789abcdefABCDEF",
    "Issued At: 2030-01-01T00:00:00.000Z",
    "Expiration Time: 2030-01-01T00:05:00.000Z",
    `Request ID: ${overrides.requestId ?? CHALLENGE_ID}`,
  ].join("\n");
}

function challenge(overrides: Partial<WalletChallengeResponse> = {}): WalletChallengeResponse {
  return { challenge_id: CHALLENGE_ID, message: serverMessage(), expires_at: "2030-01-01T00:05:00.000000Z", ...overrides };
}

const bound: WalletProofResponse = { binding_id: "22222222-2222-4222-8222-222222222222", version: 1, purpose: "BIND" };
const current: WalletCurrentBindingResponse = { binding_id: bound.binding_id, version: 1, address: ADDRESS, chain_id: CHAIN_ID };

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json", "X-Request-ID": REQUEST_ID, "Cache-Control": "no-store" },
  });
}

function refusal(status: number, code: WalletErrorCode): Response {
  return json({ error: { code, message: "Fixed public text.", request_id: REQUEST_ID } }, status);
}

interface ProviderOptions {
  accounts?: unknown;
  chainId?: unknown;
  signature?: unknown;
  failOn?: { method: string; error: unknown };
}

function fakeProvider(options: ProviderOptions = {}) {
  const calls: { method: string; params?: readonly unknown[] }[] = [];
  const provider: Eip1193Provider = {
    request: vi.fn(async (args: { method: string; params?: readonly unknown[] }) => {
      calls.push(args);
      if (options.failOn?.method === args.method) throw options.failOn.error;
      if (args.method === "eth_requestAccounts") return options.accounts ?? [ADDRESS.toLowerCase()];
      if (args.method === "eth_chainId") return options.chainId ?? "0x" + CHAIN_ID.toString(16);
      if (args.method === "personal_sign") return options.signature ?? SIGNATURE;
      throw new Error(`unexpected method ${args.method}`);
    }),
  };
  return { provider, calls };
}

function fakeSend(...responses: (Response | Error)[]) {
  const queue = [...responses];
  const send = vi.fn<AuthorizedFetch>(async () => {
    const next = queue.shift();
    if (next === undefined) throw new Error("unexpected request");
    if (!(next instanceof Response)) throw next;
    return next;
  });
  return send;
}

function adapter(provider: Eip1193Provider | null | undefined, send: AuthorizedFetch) {
  return createWalletAdapter({ provider, send, now: () => NOW });
}

async function failureOf(promise: Promise<unknown>): Promise<WalletAdapterError> {
  try { await promise; } catch (error) {
    expect(error).toBeInstanceOf(WalletAdapterError);
    return error as WalletAdapterError;
  }
  throw new Error("expected a WalletAdapterError");
}

describe("wallet adapter: link flow", () => {
  it("signs the exact server text and submits the proof with the same text", async () => {
    const issued = challenge();
    const { provider, calls } = fakeProvider();
    const send = fakeSend(json(issued, 201), json(bound));

    await expect(adapter(provider, send).linkWallet({ address: ADDRESS, expectedChainId: CHAIN_ID })).resolves.toEqual(bound);

    const sign = calls.find((call) => call.method === "personal_sign");
    expect(sign?.params?.[0]).toBe(issued.message); // byte for byte, line feeds included
    expect(sign?.params?.[1]).toBe(ADDRESS.toLowerCase());
    expect(calls.map((call) => call.method)).toEqual(["eth_requestAccounts", "eth_chainId", "personal_sign"]);

    const [challengePath, challengeInit] = send.mock.calls[0];
    expect(challengePath).toBe("/api/v1/wallet/challenges");
    expect(challengeInit?.method).toBe("POST");
    expect(JSON.parse(String(challengeInit?.body))).toEqual({ address: ADDRESS });
    const [proofPath, proofInit] = send.mock.calls[1];
    expect(proofPath).toBe("/api/v1/wallet/bindings");
    const proof = JSON.parse(String(proofInit?.body)) as WalletProofRequest;
    expect(proof).toEqual({ challenge_id: CHALLENGE_ID, message: issued.message, signature: SIGNATURE });
    expect(proof.message).toBe(issued.message);
    expect(new Headers(proofInit?.headers).get("Content-Type")).toBe("application/json");
  });

  it("returns REBIND as the server decided and sends no purpose field", async () => {
    const { provider } = fakeProvider();
    const send = fakeSend(json(challenge(), 201), json({ ...bound, version: 2, purpose: "REBIND" }));
    await expect(adapter(provider, send).linkWallet({ address: ADDRESS })).resolves.toMatchObject({ purpose: "REBIND", version: 2 });
    expect(Object.keys(JSON.parse(String(send.mock.calls[1][1]?.body)))).toEqual(["challenge_id", "message", "signature"]);
  });

  it("never switches the chain or touches a global", async () => {
    const { provider, calls } = fakeProvider({ chainId: "0x1" });
    const send = fakeSend();
    const error = await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS, expectedChainId: CHAIN_ID }));
    expect(error.code).toBe("CHAIN_MISMATCH");
    expect(calls.some((call) => call.method.startsWith("wallet_"))).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect((globalThis as { ethereum?: unknown }).ethereum).toBeUndefined();
  });
});

describe("wallet adapter: provider and wallet failures", () => {
  it("reports a missing provider without any request", async () => {
    const send = fakeSend();
    for (const missing of [null, undefined]) {
      const error = await failureOf(adapter(missing, send).linkWallet({ address: ADDRESS }));
      expect(error.code).toBe("PROVIDER_MISSING");
    }
    expect(send).not.toHaveBeenCalled();
  });

  it("maps a 4001 rejection of the account request and of the signature to USER_REJECTED", async () => {
    const rejected = { code: 4001, message: "User rejected the request." };
    const first = fakeProvider({ failOn: { method: "eth_requestAccounts", error: rejected } });
    const sendA = fakeSend();
    expect((await failureOf(adapter(first.provider, sendA).linkWallet({ address: ADDRESS }))).code).toBe("USER_REJECTED");
    expect(sendA).not.toHaveBeenCalled();

    const second = fakeProvider({ failOn: { method: "personal_sign", error: rejected } });
    const sendB = fakeSend(json(challenge(), 201));
    const error = await failureOf(adapter(second.provider, sendB).linkWallet({ address: ADDRESS }));
    expect(error.code).toBe("USER_REJECTED");
    expect(sendB).toHaveBeenCalledTimes(1); // no proof is submitted
    expect(error.outcomeUnknown).toBe(false);
  });

  it("maps another provider error to PROVIDER_ERROR without echoing its text", async () => {
    const { provider } = fakeProvider({ failOn: { method: "personal_sign", error: { code: -32603, message: "secret detail" } } });
    const error = await failureOf(adapter(provider, fakeSend(json(challenge(), 201))).linkWallet({ address: ADDRESS }));
    expect(error.code).toBe("PROVIDER_ERROR");
    expect(error.message).not.toContain("secret detail");
  });

  it("refuses a wallet whose account is not the requested address", async () => {
    const { provider } = fakeProvider({ accounts: ["0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"] });
    const send = fakeSend();
    expect((await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }))).code).toBe("ACCOUNT_MISMATCH");
    expect(send).not.toHaveBeenCalled();
  });

  it("refuses a malformed requested address and a malformed account list", async () => {
    const { provider } = fakeProvider();
    expect((await failureOf(adapter(provider, fakeSend()).linkWallet({ address: "0x123" }))).code).toBe("INVALID_ADDRESS");
    const empty = fakeProvider({ accounts: [] });
    expect((await failureOf(adapter(empty.provider, fakeSend()).linkWallet({ address: ADDRESS }))).code).toBe("PROVIDER_ERROR");
  });

  it("refuses when the challenge chain differs from the wallet chain, before asking for a signature", async () => {
    const { provider, calls } = fakeProvider(); // wallet on 31337
    const send = fakeSend(json(challenge({ message: serverMessage({ chain: 1 }) }), 201));
    expect((await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }))).code).toBe("CHAIN_MISMATCH");
    expect(calls.some((call) => call.method === "personal_sign")).toBe(false);
  });

  it("refuses a challenge for another address or another request id, before asking for a signature", async () => {
    for (const message of [
      serverMessage({ address: "0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC" }),
      serverMessage({ requestId: "33333333-3333-4333-8333-333333333333" }),
    ]) {
      const { provider, calls } = fakeProvider();
      const send = fakeSend(json(challenge({ message }), 201));
      expect((await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }))).code).toBe("INVALID_RESPONSE");
      expect(calls.some((call) => call.method === "personal_sign")).toBe(false);
    }
  });

  it("refuses to sign a challenge that has already expired locally", async () => {
    const { provider, calls } = fakeProvider();
    const send = fakeSend(json(challenge({ expires_at: "2029-12-31T23:59:59.000000Z" }), 201));
    expect((await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }))).code).toBe("CHALLENGE_EXPIRED_LOCAL");
    expect(calls.some((call) => call.method === "personal_sign")).toBe(false);
  });

  it("refuses a signature that is not 0x plus 130 hex characters, without submitting it", async () => {
    const { provider } = fakeProvider({ signature: "0xdeadbeef" });
    const send = fakeSend(json(challenge(), 201));
    const error = await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }));
    expect(error.code).toBe("INVALID_SIGNATURE");
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe("wallet adapter: server errors", () => {
  const cases: [string, number, WalletErrorCode][] = [
    ["challenge unknown", 404, "WALLET_CHALLENGE_NOT_FOUND"],
    ["challenge replay", 409, "WALLET_CHALLENGE_CONSUMED"],
    ["challenge expired", 409, "WALLET_CHALLENGE_EXPIRED"],
    ["stale binding", 409, "WALLET_BINDING_STALE"],
    ["address in use", 409, "WALLET_ADDRESS_IN_USE"],
    ["proof invalid", 422, "WALLET_PROOF_INVALID"],
    ["rate limited", 429, "RATE_LIMITED"],
    ["forbidden role", 403, "FORBIDDEN"],
    ["unknown field", 400, "UNKNOWN_FIELD"],
  ];

  it.each(cases)("maps a proof refusal: %s", async (_name, status, code) => {
    const { provider } = fakeProvider();
    const send = fakeSend(json(challenge(), 201), refusal(status, code));
    const error = await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }));
    expect(error.code).toBe(code);
    expect(error.status).toBe(status);
    expect(error.requestId).toBe(REQUEST_ID);
    expect(error.outcomeUnknown).toBe(false);
  });

  it("keeps a challenge refusal as a refusal (rate limit, validation, 401)", async () => {
    for (const [status, code] of [[429, "RATE_LIMITED"], [422, "VALIDATION_ERROR"], [401, "UNAUTHORIZED"], [403, "FORBIDDEN"]] as const) {
      const { provider } = fakeProvider();
      const error = await failureOf(adapter(provider, fakeSend(refusal(status, code))).linkWallet({ address: ADDRESS }));
      expect(error.code).toBe(code);
    }
  });

  it("treats a 503 after the proof as an unknown outcome and a 503 on the challenge as not", async () => {
    const { provider } = fakeProvider();
    const proof = await failureOf(
      adapter(provider, fakeSend(json(challenge(), 201), refusal(503, "DEPENDENCY_UNAVAILABLE"))).linkWallet({ address: ADDRESS }),
    );
    expect(proof.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(proof.outcomeUnknown).toBe(true);
    const early = await failureOf(
      adapter(fakeProvider().provider, fakeSend(refusal(503, "DEPENDENCY_UNAVAILABLE"))).linkWallet({ address: ADDRESS }),
    );
    expect(early.outcomeUnknown).toBe(false);
  });

  it("maps an unknown error code or a non-JSON error body to INTERNAL_ERROR", async () => {
    const odd = new Response("<html>bad gateway</html>", { status: 502 });
    const error = await failureOf(adapter(fakeProvider().provider, fakeSend(odd)).linkWallet({ address: ADDRESS }));
    expect(error.code).toBe("INTERNAL_ERROR");
    const unknownCode = json({ error: { code: "SOMETHING_NEW", message: "x", request_id: REQUEST_ID } }, 400);
    expect((await failureOf(adapter(fakeProvider().provider, fakeSend(unknownCode)).linkWallet({ address: ADDRESS }))).code)
      .toBe("INTERNAL_ERROR");
  });

  it("maps network loss to NETWORK_ERROR, ambiguous only after the proof was sent", async () => {
    const network = () => new AuthApiError("NETWORK_ERROR", 0);
    const early = await failureOf(adapter(fakeProvider().provider, fakeSend(network())).linkWallet({ address: ADDRESS }));
    expect(early.code).toBe("NETWORK_ERROR");
    expect(early.outcomeUnknown).toBe(false);
    const late = await failureOf(
      adapter(fakeProvider().provider, fakeSend(json(challenge(), 201), network())).linkWallet({ address: ADDRESS }),
    );
    expect(late.code).toBe("NETWORK_ERROR");
    expect(late.outcomeUnknown).toBe(true);
  });

  it("rejects malformed success bodies; a malformed proof answer is an unknown outcome", async () => {
    const badChallenge = await failureOf(
      adapter(fakeProvider().provider, fakeSend(json({ ...challenge(), extra: 1 }, 201))).linkWallet({ address: ADDRESS }),
    );
    expect(badChallenge.code).toBe("INVALID_RESPONSE");
    const badProof = await failureOf(
      adapter(fakeProvider().provider, fakeSend(json(challenge(), 201), json({ binding_id: "x" }))).linkWallet({ address: ADDRESS }),
    );
    expect(badProof.code).toBe("INVALID_RESPONSE");
    expect(badProof.outcomeUnknown).toBe(true);
  });

  it("lets an abort through unchanged", async () => {
    const abort = new DOMException("aborted", "AbortError");
    await expect(adapter(fakeProvider().provider, fakeSend(abort)).linkWallet({ address: ADDRESS })).rejects.toBe(abort);
  });
});

describe("wallet adapter: leakage", () => {
  it("never puts the message or signature in an error, a log or a request other than the proof", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((name) => vi.spyOn(console, name));
    const issued = challenge();
    const { provider } = fakeProvider();
    const send = fakeSend(json(issued, 201), refusal(422, "WALLET_PROOF_INVALID"));
    const error = await failureOf(adapter(provider, send).linkWallet({ address: ADDRESS }));
    expect(JSON.stringify({ message: error.message, code: error.code })).not.toContain(SIGNATURE);
    expect(error.message).not.toContain("Nonce");
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
    expect(String(send.mock.calls[0][1]?.body)).not.toContain(SIGNATURE);
    spies.forEach((spy) => spy.mockRestore());
  });
});

describe("wallet adapter: current binding", () => {
  it("reads the caller's own binding with a GET and no body", async () => {
    const send = fakeSend(json(current));
    await expect(adapter(undefined, send).currentBinding()).resolves.toEqual(current);
    expect(send.mock.calls[0][0]).toBe("/api/v1/wallet/bindings/current");
    expect(send.mock.calls[0][1]?.method).toBe("GET");
    expect(send.mock.calls[0][1]?.body).toBeUndefined();
  });

  it("returns null on 404 NOT_FOUND and throws on other refusals and bad bodies", async () => {
    await expect(adapter(undefined, fakeSend(refusal(404, "NOT_FOUND"))).currentBinding()).resolves.toBeNull();
    expect((await failureOf(adapter(undefined, fakeSend(refusal(403, "FORBIDDEN"))).currentBinding())).code).toBe("FORBIDDEN");
    expect((await failureOf(adapter(undefined, fakeSend(refusal(404, "WALLET_CHALLENGE_NOT_FOUND"))).currentBinding())).code)
      .toBe("WALLET_CHALLENGE_NOT_FOUND");
    expect((await failureOf(adapter(undefined, fakeSend(json({ ...current, address: "nope" }))).currentBinding())).code)
      .toBe("INVALID_RESPONSE");
    expect((await failureOf(adapter(undefined, fakeSend(new AuthApiError("NETWORK_ERROR", 0))).currentBinding())).code)
      .toBe("NETWORK_ERROR");
  });
});
