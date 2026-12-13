import { createAuthorizedFetch } from "./authorizedFetch";
import type { AuthorizedFetch } from "./authorizedFetch";
import { AuthApiError, isAbortError } from "./auth";
import type { SessionStore } from "./session";

export interface AdminDashboardCounts {
  worker_count: number;
  listing_count: number;
  queued_jobs: number;
  running_jobs: number;
  completed_jobs: number;
  failed_jobs: number;
  accepted_signed_results: number;
  rejected_inbox_results: number;
  open_disputes: number;
}

export interface AdminDashboardApi {
  read(signal?: AbortSignal): Promise<AdminDashboardCounts>;
}

const COUNT_FIELDS = [
  "worker_count",
  "listing_count",
  "queued_jobs",
  "running_jobs",
  "completed_jobs",
  "failed_jobs",
  "accepted_signed_results",
  "rejected_inbox_results",
  "open_disputes",
] as const satisfies readonly (keyof AdminDashboardCounts)[];

const failureMessages: Record<string, string> = {
  UNAUTHENTICATED: "Your session has expired. Sign in again.",
  UNAUTHORIZED: "Your session has expired. Sign in again.",
  FORBIDDEN: "You do not have access to the Admin Dashboard.",
  DEPENDENCY_UNAVAILABLE: "Dashboard data is temporarily unavailable.",
  NETWORK_ERROR: "Dashboard data is temporarily unavailable.",
  INVALID_RESPONSE: "Dashboard data could not be validated.",
};

export class AdminDashboardApiError extends Error {
  constructor(public readonly code: string, public readonly status: number) {
    super(failureMessages[code] ?? "Dashboard data could not be loaded.");
    this.name = "AdminDashboardApiError";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseCounts(value: unknown): AdminDashboardCounts {
  if (!isRecord(value)) throw new AdminDashboardApiError("INVALID_RESPONSE", 502);
  const actual = Object.keys(value).sort();
  const expected = [...COUNT_FIELDS].sort();
  if (actual.length !== expected.length || actual.some((field, index) => field !== expected[index])) {
    throw new AdminDashboardApiError("INVALID_RESPONSE", 502);
  }
  for (const field of COUNT_FIELDS) {
    const count = value[field];
    if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) {
      throw new AdminDashboardApiError("INVALID_RESPONSE", 502);
    }
  }
  return value as unknown as AdminDashboardCounts;
}

function statusCode(status: number): string {
  if (status === 401) return "UNAUTHENTICATED";
  if (status === 403) return "FORBIDDEN";
  if (status === 503) return "DEPENDENCY_UNAVAILABLE";
  return "REQUEST_FAILED";
}

export function createAdminDashboardApiFromAuthorizedFetch(send: AuthorizedFetch): AdminDashboardApi {
  return {
    async read(signal) {
      let response: Response;
      try {
        response = await send("/api/v1/dashboard/admin", { method: "GET", signal });
      } catch (error) {
        if (isAbortError(error)) throw error;
        if (error instanceof AuthApiError) throw new AdminDashboardApiError(error.code, error.status);
        throw new AdminDashboardApiError("NETWORK_ERROR", 0);
      }
      if (!response.ok) throw new AdminDashboardApiError(statusCode(response.status), response.status);
      try {
        return parseCounts(await response.json());
      } catch (error) {
        if (error instanceof AdminDashboardApiError) throw error;
        throw new AdminDashboardApiError("INVALID_RESPONSE", 502);
      }
    },
  };
}

export function createAdminDashboardApi(session: SessionStore, fetcher?: typeof fetch): AdminDashboardApi {
  const send = fetcher === undefined ? createAuthorizedFetch(session) : createAuthorizedFetch(session, fetcher);
  return createAdminDashboardApiFromAuthorizedFetch(send);
}
