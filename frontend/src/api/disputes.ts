import { createAuthorizedFetch } from "./authorizedFetch";
import type { AuthorizedFetch } from "./authorizedFetch";
import { AuthApiError, isAbortError } from "./auth";
import type { SessionStore } from "./session";

export type DisputeStatus = "OPEN" | "RESOLVED";
export type DisputeDecision = "UPHELD" | "REJECTED" | null;

export interface DisputeReadResponse {
  id: string;
  job_id: string;
  status: DisputeStatus;
  decision: DisputeDecision;
  reason: string | null;
  filed_at: string;
  resolved_at: string | null;
  decision_reason: string | null;
}

export interface DisputesApi {
  getForJob(jobId: string, signal?: AbortSignal): Promise<DisputeReadResponse>;
  fileForJob(jobId: string, reason: string, signal?: AbortSignal): Promise<DisputeReadResponse>;
}

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const responseKeys = ["id", "job_id", "status", "decision", "reason", "filed_at", "resolved_at", "decision_reason"] as const;
const safeMessages: Record<string, string> = {
  DISPUTE_NOT_FOUND: "No visible dispute record exists for this Job.",
  JOB_NOT_FOUND: "This Job is not available for dispute filing.",
  DISPUTE_NOT_ELIGIBLE: "This Job is not eligible for a Dispute.",
  DISPUTE_ALREADY_EXISTS: "A Dispute has already been filed for this Job.",
  DISPUTE_WINDOW_CLOSED: "The Dispute filing window is closed.",
  VALIDATION_ERROR: "Enter a valid dispute reason.",
  PAYLOAD_TOO_LARGE: "The dispute reason is too long.",
  INVALID_JSON: "The dispute request could not be read.",
  UNKNOWN_FIELD: "The dispute request contains an unsupported field.",
  DEPENDENCY_UNAVAILABLE: "The dispute service is temporarily unavailable.",
  UNAUTHENTICATED: "Your session is no longer valid. Sign in again.",
  UNAUTHORIZED: "Your session is no longer valid. Sign in again.",
  FORBIDDEN: "You are not allowed to view this dispute.",
  NETWORK_ERROR: "Could not connect to the dispute service.",
  INVALID_RESPONSE: "The server returned invalid dispute data.",
  INTERNAL_ERROR: "Dispute status could not be loaded. Please try again.",
};

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index]);
}

function validTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

export class DisputesApiError extends Error {
  constructor(
    public readonly code: string,
    public readonly status: number,
    public readonly requestId?: string,
  ) {
    super(safeMessages[code] ?? "Dispute status could not be loaded. Please try again.");
    this.name = "DisputesApiError";
  }
}

function parseRequestId(response: Response, payload: unknown): string | undefined {
  const headerId = response.headers.get("X-Request-ID");
  if (headerId && UUID_V4.test(headerId)) return headerId;
  if (isObject(payload) && isObject(payload.error) && typeof payload.error.request_id === "string" && UUID_V4.test(payload.error.request_id)) {
    return payload.error.request_id;
  }
  return undefined;
}

function parseDispute(value: unknown, expectedJobId: string): DisputeReadResponse {
  if (!isObject(value) || !exactKeys(value, responseKeys)) throw new DisputesApiError("INVALID_RESPONSE", 502);
  if (
    typeof value.id !== "string" || !UUID_V4.test(value.id) ||
    value.job_id !== expectedJobId ||
    (value.status !== "OPEN" && value.status !== "RESOLVED") ||
    (value.status === "OPEN" && (value.decision !== null || value.resolved_at !== null)) ||
    (value.status === "RESOLVED" && (value.decision === null || value.resolved_at === null)) ||
    !(value.decision === null || value.decision === "UPHELD" || value.decision === "REJECTED") ||
    !(value.reason === null || typeof value.reason === "string") ||
    !validTimestamp(value.filed_at) ||
    !(value.resolved_at === null || validTimestamp(value.resolved_at)) ||
    !(value.decision_reason === null || typeof value.decision_reason === "string")
  ) throw new DisputesApiError("INVALID_RESPONSE", 502);
  return value as unknown as DisputeReadResponse;
}

async function parseFailure(response: Response): Promise<DisputesApiError> {
  let payload: unknown;
  try { payload = await response.json(); } catch { payload = undefined; }
  const code = isObject(payload) && isObject(payload.error) && typeof payload.error.code === "string"
    ? payload.error.code
    : ({ 401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "DISPUTE_NOT_FOUND", 503: "DEPENDENCY_UNAVAILABLE" } as Record<number, string>)[response.status]
      ?? "INTERNAL_ERROR";
  return new DisputesApiError(code, response.status, parseRequestId(response, payload));
}

export function createDisputesApiFromAuthorizedFetch(send: AuthorizedFetch): DisputesApi {
  return {
    async getForJob(jobId, signal) {
      if (!UUID_V4.test(jobId)) throw new TypeError("job_id must be a canonical lowercase UUIDv4");
      let response: Response;
      try {
        response = await send(`/api/v1/jobs/${jobId}/dispute`, { method: "GET", signal });
      } catch (error) {
        if (isAbortError(error)) throw error;
        if (error instanceof AuthApiError) throw new DisputesApiError(error.code, error.status, error.requestId);
        throw new DisputesApiError("NETWORK_ERROR", 0);
      }
      if (!response.ok) throw await parseFailure(response);
      let payload: unknown;
      try { payload = await response.json(); } catch { throw new DisputesApiError("INVALID_RESPONSE", 502); }
      return parseDispute(payload, jobId);
    },
    async fileForJob(jobId, reason, signal) {
      if (!UUID_V4.test(jobId)) throw new TypeError("job_id must be a canonical lowercase UUIDv4");
      if (typeof reason !== "string") throw new TypeError("reason must contain 1..1000 Unicode code points");
      const normalizedReason = reason.trim();
      const codepointCount = [...normalizedReason].length;
      if (codepointCount < 1 || codepointCount > 1000) {
        throw new TypeError("reason must contain 1..1000 Unicode code points");
      }
      let response: Response;
      try {
        response = await send(`/api/v1/jobs/${jobId}/dispute`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: normalizedReason }),
          signal,
        });
      } catch (error) {
        if (isAbortError(error)) throw error;
        if (error instanceof AuthApiError) throw new DisputesApiError(error.code, error.status, error.requestId);
        throw new DisputesApiError("NETWORK_ERROR", 0);
      }
      if (response.status !== 201) {
        if (!response.ok) throw await parseFailure(response);
        throw new DisputesApiError("INVALID_RESPONSE", 502);
      }
      let payload: unknown;
      try { payload = await response.json(); } catch { throw new DisputesApiError("INVALID_RESPONSE", 502); }
      const readback = parseDispute(payload, jobId);
      if (readback.reason !== normalizedReason) throw new DisputesApiError("INVALID_RESPONSE", 502);
      return readback;
    },
  };
}

export function createDisputesApi(session: SessionStore, fetcher?: typeof fetch): DisputesApi {
  const send = fetcher === undefined ? createAuthorizedFetch(session) : createAuthorizedFetch(session, fetcher);
  return createDisputesApiFromAuthorizedFetch(send);
}
