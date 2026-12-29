import { AuthApiError } from "./auth";
import type { AuthApi, AuthUser } from "./auth";

export type SignedOutReason = "signed-out" | "expired" | "unauthorized";

export type SessionState =
  | { status: "signed-out"; reason?: SignedOutReason }
  | { status: "restoring" }
  | { status: "signed-in"; user: AuthUser };

export interface SessionStore {
  getState(): SessionState;
  subscribe(listener: () => void): () => void;
  /** Completes local-demo restore and /me verification when a saved tab session exists. */
  ready(): Promise<void>;
  /** Current bearer token for API clients (Listings, Jobs); null when signed out or past its deadline. */
  getAccessToken(): string | null;
  signIn(loginName: string, password: string, signal?: AbortSignal): Promise<AuthUser>;
  /** Forgets the token locally first, then tells the API; the issued JWT is not revoked (section 4.4). */
  signOut(): Promise<void>;
  /**
   * For API clients that got 401. Pass the token the request was sent with: a late 401 for an
   * older token must not end a newer session.
   */
  handleUnauthorized(token: string): void;
}

interface Timers {
  now(): number;
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

const browserTimers: Timers = {
  now: () => Date.now(),
  setTimeout: (callback, ms) => globalThis.setTimeout(callback, ms),
  clearTimeout: (handle) => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
};

interface LocalDemoSessionRecord {
  accessToken: string;
  issuedAt: number;
  expiresAt: number;
}

interface SessionStoreOptions {
  /** Only the disposable local demo may keep its short-lived token across reloads. */
  persistLocalDemo?: boolean;
  storage?: Storage;
}

const LOCAL_DEMO_SESSION_KEY = "gpu-marketplace.local-demo-session.v1";
const LOCAL_DEMO_SESSION_TTL_MS = 15 * 60 * 1000;
const TOKEN_SHAPE = /^[\x21-\x7e]{1,4096}$/;

function isLocalDemoSessionRecord(value: unknown, now: number): value is LocalDemoSessionRecord {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return Object.keys(record).sort().join(",") === "accessToken,expiresAt,issuedAt"
    && typeof record.accessToken === "string"
    && TOKEN_SHAPE.test(record.accessToken)
    && typeof record.issuedAt === "number"
    && Number.isFinite(record.issuedAt)
    && record.issuedAt <= now
    && typeof record.expiresAt === "number"
    && Number.isFinite(record.expiresAt)
    && record.expiresAt - record.issuedAt === LOCAL_DEMO_SESSION_TTL_MS
    && now < record.expiresAt;
}

/**
 * Standard sessions stay in this JavaScript closure. The disposable local demo may opt into a
 * tab-scoped 15-minute record so a reload can revalidate the same JWT through /me.
 */
export function createSessionStore(api: AuthApi, timers: Timers = browserTimers, options: SessionStoreOptions = {}): SessionStore {
  let state: SessionState = { status: "signed-out" };
  let token: string | null = null;
  let deadline = 0;
  let expiry: unknown = null;
  let restorePromise: Promise<void> = Promise.resolve();
  let storage: Storage | undefined;
  if (options.persistLocalDemo) {
    try {
      storage = options.storage ?? (typeof window === "undefined" ? undefined : window.sessionStorage);
    } catch {
      storage = undefined;
    }
  }
  // Bumped on every sign-in/sign-out so a slow, older request cannot restore a session.
  let generation = 0;
  const listeners = new Set<() => void>();

  function publish(next: SessionState): void {
    state = next;
    listeners.forEach((listener) => listener());
  }

  function clear(reason: SignedOutReason): void {
    generation += 1;
    token = null;
    try { storage?.removeItem(LOCAL_DEMO_SESSION_KEY); } catch { /* storage can be unavailable */ }
    if (expiry !== null) timers.clearTimeout(expiry);
    expiry = null;
    publish({ status: "signed-out", reason });
  }

  function scheduleExpiry(): void {
    if (expiry !== null) timers.clearTimeout(expiry);
    expiry = timers.setTimeout(() => clear("expired"), Math.max(0, deadline - timers.now()));
  }

  if (storage) {
    let saved: unknown;
    try {
      const raw = storage.getItem(LOCAL_DEMO_SESSION_KEY);
      if (raw !== null) saved = JSON.parse(raw);
    } catch {
      saved = undefined;
    }
    if (isLocalDemoSessionRecord(saved, timers.now())) {
      token = saved.accessToken;
      deadline = saved.expiresAt;
      state = { status: "restoring" };
      const attempt = ++generation;
      scheduleExpiry();
      restorePromise = api.me(token).then((user) => {
        if (attempt !== generation || token !== saved.accessToken) return;
        if (timers.now() >= deadline) {
          clear("expired");
          return;
        }
        publish({ status: "signed-in", user });
      }).catch(() => {
        if (attempt === generation && token === saved.accessToken) clear("unauthorized");
      });
    } else {
      try { storage.removeItem(LOCAL_DEMO_SESSION_KEY); } catch { /* storage can be unavailable */ }
    }
  }

  return {
    getState: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    ready: () => restorePromise,
    getAccessToken() {
      // A sleeping device may not run the timer on time, so check the deadline on every use too.
      if (token !== null && timers.now() >= deadline) clear("expired");
      return token;
    },

    async signIn(loginName, password, signal) {
      if (token !== null) clear("signed-out");
      const attempt = ++generation;
      // Taken before Login is sent, so the UI never outlives the server's exp.
      const startedAt = timers.now();
      const result = await api.login(loginName, password, signal);
      const expiresAt = startedAt + result.expiresInSeconds * 1000;
      let current: AuthUser;
      try {
        // Confirm the identity from the database before showing it (Phase 1C section 2.6).
        current = await api.me(result.accessToken, signal);
        if (attempt !== generation || signal?.aborted) throw new DOMException("Sign-in superseded", "AbortError");
        if (current.id !== result.user.id) throw new AuthApiError("INVALID_RESPONSE", 502);
        // Never publish a session that is already past its deadline (slow /me, device sleep).
        if (timers.now() >= expiresAt) throw new AuthApiError("SIGN_IN_EXPIRED", 0);
      } catch (error) {
        // Best effort: the token is not revoked server-side (section 4.4), but tell the API anyway.
        api.logout(result.accessToken).catch(() => undefined);
        if (error instanceof AuthApiError && error.code === "UNAUTHORIZED") {
          throw new AuthApiError("SIGN_IN_UNCONFIRMED", error.status, error.requestId);
        }
        throw error;
      }
      token = result.accessToken;
      deadline = expiresAt;
      // The server rejects the token at exp anyway; this only returns the UI to Login on time.
      scheduleExpiry();
      try {
        storage?.setItem(LOCAL_DEMO_SESSION_KEY, JSON.stringify({
          accessToken: token,
          issuedAt: startedAt,
          expiresAt: deadline,
        } satisfies LocalDemoSessionRecord));
      } catch { /* session can continue in memory when tab storage is unavailable */ }
      publish({ status: "signed-in", user: current });
      return current;
    },

    async signOut() {
      const issued = token;
      clear("signed-out");
      if (issued === null) return;
      try {
        await api.logout(issued);
      } catch {
        // Already forgotten locally; a failed call cannot keep the session alive.
      }
    },

    handleUnauthorized(sent) {
      if (token !== null && sent === token) clear("unauthorized");
    },
  };
}
