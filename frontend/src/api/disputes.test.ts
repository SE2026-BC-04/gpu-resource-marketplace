import { describe, expect, it, vi } from "vitest";

import type { SessionStore } from "./session";
import { createDisputesApi, createDisputesApiFromAuthorizedFetch, DisputesApiError } from "./disputes";
import type { DisputeReadResponse } from "./disputes";

const JOB_ID = "33333333-3333-4333-8333-333333333333";
const DISPUTE_ID = "44444444-4444-4444-8444-444444444444";
const REQUEST_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

function session(): SessionStore {
  return {
    getState: () => ({ status: "signed-out" }),
    subscribe: () => () => undefined,
    getAccessToken: () => "test-only-token",
    signIn: vi.fn(),
    signOut: vi.fn(),
    handleUnauthorized: vi.fn(),
  } as unknown as SessionStore;
}

function response(value: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json", ...headers } });
}

function dispute(overrides: Partial<DisputeReadResponse> = {}): DisputeReadResponse {
  return {
    id: DISPUTE_ID,
    job_id: JOB_ID,
    status: "OPEN",
    decision: null,
    reason: "The persisted dispute reason",
    filed_at: "2026-12-14T08:00:00.000000Z",
    resolved_at: null,
    decision_reason: null,
    ...overrides,
  };
}

describe("Disputes API client", () => {
  it("reads the existing role-protected Job dispute projection through shared authenticated fetch", async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(response(dispute()));
    const api = createDisputesApi(session(), fetcher);

    await expect(api.getForJob(JOB_ID)).resolves.toEqual(dispute());
    const [url, init] = fetcher.mock.calls[0];
    expect(String(url)).toContain(`/api/v1/jobs/${JOB_ID}/dispute`);
    expect(init?.method).toBe("GET");
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer test-only-token");
    expect(init?.credentials).toBe("omit");
    expect(init?.cache).toBe("no-store");
  });

  it("files a Client dispute through the mounted API and validates the authoritative readback", async () => {
    const payload = dispute({ reason: "Client supplied reason" });
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(response(payload, 201));
    const api = createDisputesApi(session(), fetcher);

    await expect(api.fileForJob(JOB_ID, "  Client supplied reason  ")).resolves.toEqual(payload);
    const [url, init] = fetcher.mock.calls[0];
    expect(String(url)).toContain(`/api/v1/jobs/${JOB_ID}/dispute`);
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer test-only-token");
    expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");
    expect(init?.body).toBe(JSON.stringify({ reason: "Client supplied reason" }));
    expect(init?.credentials).toBe("omit");
    expect(init?.cache).toBe("no-store");
  });

  it("does not accept a non-201 filing response as a successful authoritative readback", async () => {
    const api = createDisputesApiFromAuthorizedFetch(vi.fn().mockResolvedValue(response(dispute(), 200)));
    await expect(api.fileForJob(JOB_ID, "A valid reason")).rejects.toMatchObject({ code: "INVALID_RESPONSE", status: 502 });
  });

  it("rejects a readback whose persisted reason differs from the filing request", async () => {
    const api = createDisputesApiFromAuthorizedFetch(vi.fn().mockResolvedValue(response(dispute({ reason: "different" }), 201)));
    await expect(api.fileForJob(JOB_ID, "A valid reason")).rejects.toMatchObject({ code: "INVALID_RESPONSE", status: 502 });
  });

  it("rejects empty or oversized filing reasons before sending", async () => {
    const send = vi.fn();
    const api = createDisputesApiFromAuthorizedFetch(send);
    await expect(api.fileForJob(JOB_ID, "  ")).rejects.toThrow("1..1000");
    await expect(api.fileForJob(JOB_ID, "x".repeat(1001))).rejects.toThrow("1..1000");
    expect(send).not.toHaveBeenCalled();
  });

  it("counts emoji as Unicode code points at the 1000 point boundary", async () => {
    const acceptedReason = "🙂".repeat(600);
    const acceptedSend = vi.fn().mockResolvedValue(response(dispute({ reason: acceptedReason }), 201));
    const acceptedApi = createDisputesApiFromAuthorizedFetch(acceptedSend);

    await expect(acceptedApi.fileForJob(JOB_ID, acceptedReason)).resolves.toEqual(
      dispute({ reason: acceptedReason }),
    );

    const rejectedSend = vi.fn();
    const rejectedApi = createDisputesApiFromAuthorizedFetch(rejectedSend);
    await expect(rejectedApi.fileForJob(JOB_ID, "🙂".repeat(1_001))).rejects.toThrow("1..1000");
    expect(rejectedSend).not.toHaveBeenCalled();
  });

  it("maps ambiguous dependency failure to a redacted error without retrying", async () => {
    const send = vi.fn().mockResolvedValue(response({
      error: { code: "DEPENDENCY_UNAVAILABLE", message: "private commit/readback detail", request_id: REQUEST_ID },
    }, 503));
    const api = createDisputesApiFromAuthorizedFetch(send);
    await expect(api.fileForJob(JOB_ID, "A valid reason")).rejects.toMatchObject({
      name: "DisputesApiError", code: "DEPENDENCY_UNAVAILABLE", status: 503, requestId: REQUEST_ID,
      message: "The dispute service is temporarily unavailable.",
    });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("rejects invalid job IDs before sending a request", async () => {
    const send = vi.fn();
    const api = createDisputesApiFromAuthorizedFetch(send);
    await expect(api.getForJob("not-a-uuid")).rejects.toThrow("canonical lowercase UUIDv4");
    expect(send).not.toHaveBeenCalled();
  });

  it.each(["UPHELD", "REJECTED"] as const)("accepts a consistent RESOLVED projection with decision %s", async (decision) => {
    const payload = dispute({
      status: "RESOLVED",
      decision,
      resolved_at: "2026-12-14T09:00:00.000000Z",
    });
    const api = createDisputesApiFromAuthorizedFetch(vi.fn().mockResolvedValue(response(payload)));
    await expect(api.getForJob(JOB_ID)).resolves.toEqual(payload);
  });

  it.each([
    [404, "DISPUTE_NOT_FOUND"],
    [503, "DEPENDENCY_UNAVAILABLE"],
  ])("maps HTTP %i to a sanitized client error", async (status, code) => {
    const send = vi.fn().mockResolvedValue(response({
      error: { code, message: "database role and internal details", request_id: REQUEST_ID },
    }, status, { "X-Request-ID": REQUEST_ID }));
    const api = createDisputesApiFromAuthorizedFetch(send);
    await expect(api.getForJob(JOB_ID)).rejects.toMatchObject({
      name: "DisputesApiError", code, status, requestId: REQUEST_ID,
    });
    try {
      await api.getForJob(JOB_ID);
    } catch (error) {
      expect(error).toBeInstanceOf(DisputesApiError);
      expect((error as Error).message).not.toContain("database role");
    }
  });

  it.each([
    [dispute({ job_id: "55555555-5555-4555-8555-555555555555" }), "job identity mismatch"],
    [{ ...dispute(), unexpected: "field" }, "extra response field"],
    [dispute({ status: "PENDING" as DisputeReadResponse["status"] }), "unsupported status"],
    [dispute({ resolved_at: "invalid timestamp" }), "invalid timestamp"],
    [dispute({ decision: "UPHELD" }), "OPEN cannot have a decision"],
    [dispute({ resolved_at: "2026-12-14T09:00:00.000000Z" }), "OPEN cannot have resolved_at"],
    [dispute({ status: "RESOLVED", decision: "UPHELD", resolved_at: null }), "RESOLVED requires resolved_at"],
    [dispute({ status: "RESOLVED", decision: null, resolved_at: "2026-12-14T09:00:00.000000Z" }), "RESOLVED requires a decision"],
    [dispute({ status: "RESOLVED", decision: "UPHELD", resolved_at: "invalid timestamp" }), "RESOLVED requires valid resolved_at"],
  ])("rejects malformed projections: %s", async (payload, _scenario) => {
    const api = createDisputesApiFromAuthorizedFetch(vi.fn().mockResolvedValue(response(payload)));
    await expect(api.getForJob(JOB_ID)).rejects.toMatchObject({ code: "INVALID_RESPONSE", status: 502 });
  });

  it("preserves abort errors and does not turn cancellation into an API failure", async () => {
    const abort = new DOMException("Aborted", "AbortError");
    const api = createDisputesApiFromAuthorizedFetch(vi.fn().mockRejectedValue(abort));
    await expect(api.getForJob(JOB_ID)).rejects.toBe(abort);
  });
});
