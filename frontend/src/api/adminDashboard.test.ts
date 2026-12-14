import { describe, expect, it, vi } from "vitest";

import { createAdminDashboardApiFromAuthorizedFetch } from "./adminDashboard";

const counts = {
  worker_count: 147,
  listing_count: 600,
  queued_jobs: 30,
  running_jobs: 8,
  completed_jobs: 12000,
  failed_jobs: 3,
  accepted_signed_results: 11998,
  rejected_inbox_results: 2,
  open_disputes: 1,
};

describe("Admin Dashboard API", () => {
  it("reads and validates exactly the approved nine count fields", async () => {
    const send = vi.fn().mockResolvedValue(new Response(JSON.stringify(counts), { status: 200 }));
    const api = createAdminDashboardApiFromAuthorizedFetch(send);

    await expect(api.read()).resolves.toEqual(counts);
    expect(send).toHaveBeenCalledWith("/api/v1/dashboard/admin", { method: "GET", signal: undefined });
  });

  it.each([
    ["missing field", Object.fromEntries(Object.entries(counts).filter(([key]) => key !== "failed_jobs"))],
    ["extra field", { ...counts, private_value: 1 }],
    ["negative count", { ...counts, rejected_inbox_results: -1 }],
    ["fractional count", { ...counts, open_disputes: 1.5 }],
    ["unsafe integer", { ...counts, worker_count: Number.MAX_SAFE_INTEGER + 1 }],
  ])("rejects %s instead of fabricating a value", async (_label, payload) => {
    const api = createAdminDashboardApiFromAuthorizedFetch(
      vi.fn().mockResolvedValue(new Response(JSON.stringify(payload), { status: 200 })),
    );

    await expect(api.read()).rejects.toMatchObject({ code: "INVALID_RESPONSE" });
  });

  it("turns service failures into a generic error without exposing server details", async () => {
    const api = createAdminDashboardApiFromAuthorizedFetch(
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "private database detail" }), { status: 503 })),
    );

    const error = await api.read().catch((failure: unknown) => failure);
    expect(error).toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
    expect(error).not.toHaveProperty("message", "private database detail");
  });
});
