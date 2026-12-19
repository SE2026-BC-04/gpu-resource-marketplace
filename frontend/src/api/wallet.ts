import { AuthApiError, isAbortError } from "./auth";
import type { AuthorizedFetch } from "./authorizedFetch";
import type {
  WalletChallengeResponse,
  WalletCurrentBindingResponse,
  WalletErrorCode,
  WalletProofResponse,
} from "./wallet.types";

/**
 * C-WALLET (C03A) frontend adapter, API Contract section 14.7 (DEC-P3-CWALLET-HTTP-01).
 *
 * The EIP-1193 provider is an argument: nothing here reads `window.ethereum`. The adapter never handles a private
 * key, never switches the chain (it only reads `eth_chainId`) and never stores or logs the message or the signature:
 * both live in local variables of one `linkWallet` call. The routes are not mounted yet (TV1), so nothing here is
 * activated.
 */

export interface Eip1193Provider {
  request(args: { method: string; params?: readonly unknown[] }): Promise<unknown>;
}

export type WalletAdapterErrorCode =
  | "PROVIDER_MISSING"
  | "USER_REJECTED"
  | "PROVIDER_ERROR"
  | "ACCOUNT_MISMATCH"
  | "CHAIN_MISMATCH"
  | "CHALLENGE_EXPIRED_LOCAL"
  | "INVALID_ADDRESS"
  | "INVALID_RESPONSE"
  | "INVALID_SIGNATURE"
  | "NETWORK_ERROR"
  | WalletErrorCode;

const safeMessages: Record<string, string> = {
  PROVIDER_MISSING: "No wallet was found in this browser.",
  USER_REJECTED: "The wallet request was rejected.",
  PROVIDER_ERROR: "The wallet could not complete the request.",
  ACCOUNT_MISMATCH: "The connected wallet account is not the address you asked to link.",
  CHAIN_MISMATCH: "The wallet is on a different chain than the challenge. Switch the chain in the wallet and retry.",
  CHALLENGE_EXPIRED_LOCAL: "The wallet challenge expired before it could be signed. Request a new one.",
  INVALID_ADDRESS: "The wallet address is not a valid EIP-55 address.",
  INVALID_RESPONSE: "The server returned invalid wallet data.",
  INVALID_SIGNATURE: "The wallet returned an invalid signature.",
  NETWORK_ERROR: "Could not connect to the server.",
  UNAUTHORIZED: "Your session is no longer valid. Sign in again.",
  FORBIDDEN: "This account cannot link a wallet.",
  NOT_FOUND: "No wallet is linked to this account.",
  WALLET_PROOF_INVALID: "The wallet proof was not accepted. Request a new challenge.",
  WALLET_CHALLENGE_NOT_FOUND: "The wallet challenge was not found. Request a new one.",
  WALLET_CHALLENGE_CONSUMED: "The wallet challenge was already used. Check the current wallet binding.",
  WALLET_CHALLENGE_EXPIRED: "The wallet challenge expired. Request a new one.",
  WALLET_BINDING_STALE: "The wallet binding changed. Request a new challenge.",
  WALLET_ADDRESS_IN_USE: "This wallet address is already linked to another account.",
  RATE_LIMITED: "Too many wallet requests. Try again later.",
  DEPENDENCY_UNAVAILABLE: "The wallet service is temporarily unavailable.",
  INTERNAL_ERROR: "The wallet request could not be completed.",
  VALIDATION_ERROR: "The wallet request contains invalid values.",
};

export class WalletAdapterError extends Error {
  constructor(
    public readonly code: WalletAdapterErrorCode,
    public readonly status = 0,
    public readonly requestId?: string,
    /**
     * True when a proof may have been committed although no answer was read (503, network loss, malformed answer).
     * The caller must read `currentBinding()` before offering a retry; there is no automatic rebind.
     */
    public readonly outcomeUnknown = false,
  ) {
    // Fixed text only: never built from server text, a message or a signature.
    super(safeMessages[code] ?? "The wallet request could not be completed.");
    this.name = "WalletAdapterError";
  }
}

export interface LinkWalletInput {
  /** EIP-55 spelling of the address to link, exactly as the server requires it. */
  address: string;
  /** Optional chain the caller expects; compared with `eth_chainId`, never switched. */
  expectedChainId?: number;
  signal?: AbortSignal;
}

export interface WalletAdapter {
  /** Challenge, `personal_sign` of the exact server text, then the proof. Binds or rebinds as the server decides. */
  linkWallet(input: LinkWalletInput): Promise<WalletProofResponse>;
  /** `null` when the account has no ACTIVE binding (404 NOT_FOUND). */
  currentBinding(signal?: AbortSignal): Promise<WalletCurrentBindingResponse | null>;
}

export interface WalletAdapterOptions {
  /** `null` or `undefined` yields `PROVIDER_MISSING` on `linkWallet`. */
  provider: Eip1193Provider | null | undefined;
  send: AuthorizedFetch;
  /** Injected for tests. */
  now?: () => number;
}

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const ADDRESS = /^0x[0-9a-fA-F]{40}$/;
const SIGNATURE = /^0x[0-9a-fA-F]{130}$/;
const HEX_QUANTITY = /^0x[0-9a-fA-F]+$/;
const KNOWN_CODES: ReadonlySet<string> = new Set<WalletErrorCode>([
  "UNAUTHORIZED", "NOT_FOUND", "FORBIDDEN", "INVALID_JSON", "UNKNOWN_FIELD", "PAYLOAD_TOO_LARGE", "VALIDATION_ERROR",
  "WALLET_PROOF_INVALID", "WALLET_CHALLENGE_NOT_FOUND", "WALLET_CHALLENGE_CONSUMED", "WALLET_CHALLENGE_EXPIRED",
  "WALLET_BINDING_STALE", "WALLET_ADDRESS_IN_USE", "RATE_LIMITED", "DEPENDENCY_UNAVAILABLE", "INTERNAL_ERROR",
]);

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index]);
}

function requestIdOf(response: Response, payload: unknown): string | undefined {
  const header = response.headers.get("X-Request-ID");
  if (header && UUID_V4.test(header)) return header;
  if (isObject(payload) && isObject(payload.error) && typeof payload.error.request_id === "string"
    && UUID_V4.test(payload.error.request_id)) return payload.error.request_id;
  return undefined;
}

async function failure(response: Response, ambiguousOnServerFault: boolean): Promise<WalletAdapterError> {
  let payload: unknown;
  try { payload = await response.json(); } catch { payload = undefined; }
  const raw = isObject(payload) && isObject(payload.error) && typeof payload.error.code === "string"
    ? payload.error.code : undefined;
  const code = (raw !== undefined && KNOWN_CODES.has(raw) ? raw : "INTERNAL_ERROR") as WalletErrorCode;
  const unknown = ambiguousOnServerFault && response.status >= 500;
  return new WalletAdapterError(code, response.status, requestIdOf(response, payload), unknown);
}

function providerFailure(error: unknown): WalletAdapterError {
  const code = isObject(error) ? error.code : undefined;
  return new WalletAdapterError(code === 4001 ? "USER_REJECTED" : "PROVIDER_ERROR");
}

async function transport(
  send: AuthorizedFetch, path: string, init: RequestInit, ambiguous: boolean,
): Promise<Response> {
  try {
    return await send(path, init);
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (error instanceof AuthApiError && error.code === "UNAUTHORIZED") {
      throw new WalletAdapterError("UNAUTHORIZED", error.status, error.requestId);
    }
    throw new WalletAdapterError("NETWORK_ERROR", 0, undefined, ambiguous);
  }
}

async function readJson(response: Response, ambiguous: boolean): Promise<unknown> {
  try { return await response.json(); } catch {
    throw new WalletAdapterError("INVALID_RESPONSE", response.status, requestIdOf(response, undefined), ambiguous);
  }
}

function parseChallenge(value: unknown, status: number): WalletChallengeResponse {
  if (!isObject(value) || !exactKeys(value, ["challenge_id", "message", "expires_at"])
    || typeof value.challenge_id !== "string" || !UUID_V4.test(value.challenge_id)
    || typeof value.message !== "string" || value.message.length === 0
    || typeof value.expires_at !== "string" || !Number.isFinite(Date.parse(value.expires_at))) {
    throw new WalletAdapterError("INVALID_RESPONSE", status);
  }
  return value as unknown as WalletChallengeResponse;
}

function parseBound(value: unknown, status: number): WalletProofResponse {
  if (!isObject(value) || !exactKeys(value, ["binding_id", "version", "purpose"])
    || typeof value.binding_id !== "string" || !UUID_V4.test(value.binding_id)
    || typeof value.version !== "number" || !Number.isSafeInteger(value.version) || value.version < 1
    || (value.purpose !== "BIND" && value.purpose !== "REBIND")) {
    throw new WalletAdapterError("INVALID_RESPONSE", status, undefined, true);
  }
  return value as unknown as WalletProofResponse;
}

function parseCurrent(value: unknown, status: number): WalletCurrentBindingResponse {
  if (!isObject(value) || !exactKeys(value, ["binding_id", "version", "address", "chain_id"])
    || typeof value.binding_id !== "string" || !UUID_V4.test(value.binding_id)
    || typeof value.version !== "number" || !Number.isSafeInteger(value.version) || value.version < 1
    || typeof value.address !== "string" || !ADDRESS.test(value.address)
    || typeof value.chain_id !== "number" || !Number.isSafeInteger(value.chain_id) || value.chain_id < 1) {
    throw new WalletAdapterError("INVALID_RESPONSE", status);
  }
  return value as unknown as WalletCurrentBindingResponse;
}

function messageField(message: string, prefix: string): string | undefined {
  // The message is read, never changed: the signed text stays the server text byte for byte.
  return message.split("\n").find((line) => line.startsWith(prefix))?.slice(prefix.length);
}

const JSON_HEADERS = { "Content-Type": "application/json", Accept: "application/json" } as const;

export function createWalletAdapter(options: WalletAdapterOptions): WalletAdapter {
  const { provider, send } = options;
  const now = options.now ?? Date.now;

  async function ask(method: string, params: readonly unknown[] | undefined): Promise<unknown> {
    if (!provider) throw new WalletAdapterError("PROVIDER_MISSING");
    try {
      return await provider.request(params === undefined ? { method } : { method, params });
    } catch (error) {
      throw providerFailure(error);
    }
  }

  return {
    async linkWallet({ address, expectedChainId, signal }) {
      if (!provider) throw new WalletAdapterError("PROVIDER_MISSING");
      if (!ADDRESS.test(address)) throw new WalletAdapterError("INVALID_ADDRESS");

      const accounts = await ask("eth_requestAccounts", undefined);
      const account = Array.isArray(accounts) ? accounts[0] : undefined;
      if (typeof account !== "string" || !ADDRESS.test(account)) throw new WalletAdapterError("PROVIDER_ERROR");
      if (account.toLowerCase() !== address.toLowerCase()) throw new WalletAdapterError("ACCOUNT_MISMATCH");

      const chainHex = await ask("eth_chainId", undefined);
      if (typeof chainHex !== "string" || !HEX_QUANTITY.test(chainHex)) throw new WalletAdapterError("PROVIDER_ERROR");
      const walletChain = Number.parseInt(chainHex, 16);
      if (expectedChainId !== undefined && walletChain !== expectedChainId) {
        throw new WalletAdapterError("CHAIN_MISMATCH");
      }

      const challengeResponse = await transport(send, "/api/v1/wallet/challenges",
        { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ address }), signal }, false);
      if (!challengeResponse.ok) throw await failure(challengeResponse, false);
      const challenge = parseChallenge(await readJson(challengeResponse, false), challengeResponse.status);

      // The message is checked against what the wallet reported before the user is asked to sign it.
      const lines = challenge.message.split("\n");
      if (lines[1] !== address || messageField(challenge.message, "Request ID: ") !== challenge.challenge_id) {
        throw new WalletAdapterError("INVALID_RESPONSE", challengeResponse.status);
      }
      const messageChain = messageField(challenge.message, "Chain ID: ");
      if (messageChain === undefined || !/^[1-9][0-9]*$/.test(messageChain) || Number(messageChain) !== walletChain) {
        throw new WalletAdapterError("CHAIN_MISMATCH");
      }
      if (Date.parse(challenge.expires_at) <= now()) throw new WalletAdapterError("CHALLENGE_EXPIRED_LOCAL");

      const signed = await ask("personal_sign", [challenge.message, account]);
      if (typeof signed !== "string" || !SIGNATURE.test(signed)) throw new WalletAdapterError("INVALID_SIGNATURE");

      // From here a lost answer can hide a committed binding: failures carry `outcomeUnknown`.
      const proofResponse = await transport(send, "/api/v1/wallet/bindings", {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ challenge_id: challenge.challenge_id, message: challenge.message, signature: signed }),
        signal,
      }, true);
      if (!proofResponse.ok) throw await failure(proofResponse, true);
      return parseBound(await readJson(proofResponse, true), proofResponse.status);
    },

    async currentBinding(signal) {
      const response = await transport(send, "/api/v1/wallet/bindings/current", { method: "GET", signal }, false);
      if (response.status === 404) {
        const refusal = await failure(response, false);
        if (refusal.code === "NOT_FOUND") return null;
        throw refusal;
      }
      if (!response.ok) throw await failure(response, false);
      return parseCurrent(await readJson(response, false), response.status);
    },
  };
}
