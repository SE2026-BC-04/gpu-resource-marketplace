import { afterEach, describe, expect, it, vi } from "vitest";

import { getApiLiveness, getApiReadiness } from "./client";

afterEach(() => vi.unstubAllGlobals());

describe("API client", () => {
  it("uses the API boundary and checks the health response", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "ok" }) });
    vi.stubGlobal("fetch", fetchMock);
    expect(await getApiLiveness()).toEqual({ status: "ok" });
    expect(fetchMock).toHaveBeenCalledWith("http://localhost:8000/health/live", { signal: undefined });
  });

  it("reports non-success responses", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 503 }));
    await expect(getApiLiveness()).rejects.toThrow("503");
  });

  it("reads the existing readiness projection without inventing components", async () => {
    const readiness = {
      status: "ready",
      components: { database: "ok", callback_cleanup: "ok" },
    };
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(readiness), { status: 200, headers: { "Content-Type": "application/json" } }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(getApiReadiness()).resolves.toEqual(readiness);
    expect(fetchMock).toHaveBeenCalledWith("http://localhost:8000/health/ready", {
      signal: undefined,
      cache: "no-store",
      credentials: "omit",
    });
  });

  it("preserves real not-ready component states from the health endpoint", async () => {
    const readiness = {
      status: "not_ready",
      components: { database: "ok", auth_schema: "unavailable" },
    };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify(readiness), { status: 503, headers: { "Content-Type": "application/json" } }),
    ));

    await expect(getApiReadiness()).resolves.toEqual(readiness);
  });

  it.each([
    ["array", ["unavailable"]],
    ["object", {}],
  ])("rejects a non-string $0 readiness component value", async (_kind, componentValue) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({
        status: "not_ready",
        components: { database: componentValue },
      }), { status: 503, headers: { "Content-Type": "application/json" } }),
    ));

    await expect(getApiReadiness()).rejects.toThrow("API readiness response is invalid");
  });

  it("rejects a status/body mismatch and unknown dependency names", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ready", components: { database: "ok", made_up: "ok" } }), { status: 200 }),
    ));

    await expect(getApiReadiness()).rejects.toThrow("invalid");
  });
});
