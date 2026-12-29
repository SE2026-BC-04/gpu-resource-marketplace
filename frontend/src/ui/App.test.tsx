import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AuthApiError } from "../api/auth";
import type { AuthApi, AuthUser, LoginResult, UserRole } from "../api/auth";
import { createSessionStore } from "../api/session";
import { App } from "./App";
import { SIGN_IN_TIMEOUT_MS } from "./auth/LoginForm";

const PASSWORD = "correct horse battery staple";
const TOKEN = "header.payload.signature";

function account(role: UserRole): AuthUser {
  return { id: "8bf66294-daf8-42fa-a167-50a3a43b7b66", loginName: `demo_${role.toLowerCase()}_01`, role };
}

function setup(overrides: Partial<AuthApi> = {}, role: UserRole = "CLIENT") {
  const user = account(role);
  const api = {
    login: vi.fn<AuthApi["login"]>().mockResolvedValue({ accessToken: TOKEN, expiresInSeconds: 900, user }),
    me: vi.fn<AuthApi["me"]>().mockResolvedValue(user),
    logout: vi.fn<AuthApi["logout"]>().mockResolvedValue(undefined),
    ...overrides,
  };
  const session = createSessionStore(api);
  if (window.location.hash === "") window.location.hash = "#/login";
  render(<App session={session} />);
  return { api, session, user };
}

function fillAndSubmit(loginName: string, password = PASSWORD) {
  fireEvent.change(screen.getByLabelText("Tên đăng nhập"), { target: { value: loginName } });
  fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "Đăng nhập" }));
}

afterEach(() => {
  window.location.hash = "";
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("App shell with Login", () => {
  it("masks the password on the Login page until the visitor asks to see it", () => {
    setup();
    expect(screen.getByRole("heading", { name: "Đăng nhập" })).toBeInTheDocument();
    expect(screen.getByLabelText("Mật khẩu")).toHaveAttribute("type", "password");
    fireEvent.click(screen.getByRole("button", { name: "Hiện mật khẩu" }));
    expect(screen.getByLabelText("Mật khẩu")).toHaveAttribute("type", "text");
    fireEvent.click(screen.getByRole("button", { name: "Ẩn mật khẩu" }));
    expect(screen.getByLabelText("Mật khẩu")).toHaveAttribute("type", "password");
  });

  it.each([
    ["CLIENT", "Client — thuê GPU"],
    ["WORKER", "Worker — cho thuê GPU"],
    ["ADMIN", "Admin — quản lý demo"],
  ] as const)("runs Login -> Me -> Logout for %s", async (role, label) => {
    const consoleSpies = (["log", "info", "warn", "error", "debug"] as const).map((name) => vi.spyOn(console, name));
    const { api, user } = setup({}, role);
    fillAndSubmit(user.loginName);
    expect(await screen.findByText(label)).toBeInTheDocument();
    expect(screen.getByText(user.loginName)).toBeInTheDocument();
    expect(api.login).toHaveBeenCalledWith(user.loginName, PASSWORD, expect.any(AbortSignal));
    expect(api.me).toHaveBeenCalledWith(TOKEN, expect.any(AbortSignal));
    expect(document.body.textContent).not.toContain(PASSWORD);
    expect(document.body.textContent).not.toContain(TOKEN);
    expect(screen.getByText(/Máy chủ không thu hồi mã đã cấp/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Đăng xuất" }));
    expect(await screen.findByText("Bạn đã đăng xuất.")).toBeInTheDocument();
    expect(api.logout).toHaveBeenCalledWith(TOKEN);
    expect(screen.getByLabelText("Mật khẩu")).toHaveValue("");
    consoleSpies.forEach((spy) => expect(spy).not.toHaveBeenCalled());
  });

  it("mounts the Client Dashboard with the volatile SessionStore and links to existing Jobs and Listings", async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ items: [], next_cursor: null }), {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "X-Request-ID": "8bf66294-daf8-42fa-a167-50a3a43b7b66",
        },
      }),
    );
    vi.stubGlobal("fetch", fetcher);
    const { user } = setup({}, "CLIENT");

    fillAndSubmit(user.loginName);

    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    expect(await screen.findByText("Bạn chưa có Job nào")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Xem các lượt thuê" })).toHaveAttribute("href", "#/jobs");
    expect(screen.getByRole("link", { name: "Khám phá Chợ GPU" })).toHaveAttribute("href", "#/listings");
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    const requests = fetcher.mock.calls;
    const urls = requests.map(([input]) => String(input));
    expect(urls.some((url) => url.includes("/api/v1/jobs?"))).toBe(true);
    for (const request of requests) {
      const headers = new Headers(request[1]?.headers);
      expect(headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      expect(request[1]?.cache).toBe("no-store");
      expect(request[1]?.credentials).toBe("omit");
    }
  });

  it("lets the authenticated Client choose a live marketplace Listing from the Jobs route", async () => {
    const listingId = "22222222-2222-4222-8222-222222222222";
    const workerId = "11111111-1111-4111-8111-111111111111";
    const jobId = "33333333-3333-4333-8333-333333333333";
    const listing = {
      id: listingId,
      worker: {
        id: workerId,
        display_name: "GPU Worker",
        reputation: { successful_jobs: 7, worker_fault_jobs: 1, success_rate: "0.8750" },
      },
      gpu_model: "NVIDIA A100",
      vram_gb: 80,
      total_gpu_count: 4,
      allocated_gpu_count: 1,
      available_gpu_count: 3,
      status: "ACTIVE",
      accepting_jobs: true,
      mock_price_per_hour: "2.50",
      created_at: "2026-12-14T08:00:00.000000Z",
      updated_at: "2026-12-14T08:00:00.000000Z",
    };
    const createdJob = {
      id: jobId,
      listing_id: listingId,
      worker_id: workerId,
      gpu_count: 1,
      duration_seconds: 60,
      status: "QUEUED",
      failure_reason: null,
      submitted_at: "2026-12-14T08:01:00.000000Z",
      started_at: null,
      terminal_at: null,
    };
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/api/v1/gpu-listings?")) return Response.json({ items: [listing], next_cursor: null });
      if (url.includes("/api/v1/jobs") && init?.method === "POST") return Response.json(createdJob, { status: 201 });
      if (url.includes("/api/v1/jobs?")) return Response.json({ items: [], next_cursor: null });
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetcher);
    const { user } = setup({}, "CLIENT");

    fillAndSubmit(user.loginName);
    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Xem các lượt thuê" }));
    const selector = await screen.findByRole("combobox", { name: "GPU / Listing đang cho thuê" });
    expect(fetcher).toHaveBeenCalledWith(expect.stringContaining(
      "/api/v1/gpu-listings?scope=marketplace&limit=20&status=ACTIVE",
    ), expect.objectContaining({
      headers: expect.objectContaining({ Authorization: `Bearer ${TOKEN}` }),
      cache: "no-store",
      credentials: "omit",
    }));

    fireEvent.change(selector, { target: { value: listingId } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));
    expect(await screen.findByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${jobId}\\)`))).toBeInTheDocument();
    const post = fetcher.mock.calls.find(([input, init]) => String(input).includes("/api/v1/jobs") && init?.method === "POST");
    const headers = new Headers(post?.[1]?.headers);
    expect(headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ listing_id: listingId, gpu_count: 1, duration_seconds: 60 });
  });

  it("mounts the Admin Dashboard through the authenticated canonical API", async () => {
    const dashboardCounts = {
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
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (String(input).endsWith("/health/ready")) {
        return new Response(JSON.stringify({ status: "ready", components: { database: "ok" } }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(dashboardCounts), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetcher);
    const { user } = setup({}, "ADMIN");

    fillAndSubmit(user.loginName);

    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    const summary = await screen.findByRole("group", { name: "Số liệu tổng hợp của hệ thống" });
    expect(within(summary).getByText("11.998")).toBeInTheDocument();
    expect(await screen.findByText("API báo sẵn sàng.")).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/dashboard/admin"),
      expect.objectContaining({ method: "GET", cache: "no-store", credentials: "omit" }),
    );
    expect(fetcher).toHaveBeenCalledWith("http://localhost:8000/health/ready", {
      signal: expect.any(AbortSignal),
      cache: "no-store",
      credentials: "omit",
    });
    const request = fetcher.mock.calls[0]?.[1];
    expect(new Headers(request?.headers).get("Authorization")).toBe(`Bearer ${TOKEN}`);
  });

  it("loads a persisted dispute from Client Job History through the authenticated read endpoint", async () => {
    const jobId = "33333333-3333-4333-8333-333333333355";
    const historyJob = {
      id: jobId,
      listing_id: "11111111-1111-4111-8111-111111111111",
      gpu_count: 1,
      duration_seconds: 60,
      status: "COMPLETED",
      failure_reason: null,
      submitted_at: "2026-12-01T10:00:00.000000Z",
      started_at: "2026-12-01T10:01:00.000000Z",
      terminal_at: "2026-12-01T10:02:00.000000Z",
    };
    const persistedDispute = {
      id: "44444444-4444-4444-8444-444444444444",
      job_id: jobId,
      status: "RESOLVED",
      decision: "REJECTED",
      reason: "Persisted client reason",
      filed_at: "2026-12-01T10:03:00.000000Z",
      resolved_at: "2026-12-01T11:03:00.000000Z",
      decision_reason: "Persisted reviewer reason",
    };
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes(`/api/v1/jobs/${jobId}/dispute`)) return Response.json(persistedDispute);
      if (url.includes("/api/v1/jobs?")) return Response.json({ items: [historyJob], next_cursor: null });
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetcher);
    const { user } = setup({}, "CLIENT");

    fillAndSubmit(user.loginName);
    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Xem lịch sử Job" }));
    expect(await screen.findByRole("heading", { name: "Lịch sử Job" })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Xem trạng thái tranh chấp" }));

    expect(await screen.findByText("Persisted reviewer reason")).toBeInTheDocument();
    const disputeRequest = fetcher.mock.calls.find(([input]) => String(input).includes(`/api/v1/jobs/${jobId}/dispute`));
    expect(disputeRequest).toBeDefined();
    expect(disputeRequest?.[1]?.method).toBe("GET");
    expect(new Headers(disputeRequest?.[1]?.headers).get("Authorization")).toBe(`Bearer ${TOKEN}`);
    expect(disputeRequest?.[1]?.cache).toBe("no-store");
    expect(disputeRequest?.[1]?.credentials).toBe("omit");
  });

  it("opens a Job detail from its canonical hash deep link and exposes history navigation", async () => {
    const jobId = "33333333-3333-4333-8333-333333333351";
    const response = {
      id: jobId,
      listing_id: "11111111-1111-4111-8111-111111111111",
      worker_id: "22222222-2222-4222-8222-222222222222",
      gpu_count: 1,
      duration_seconds: 60,
      status: "COMPLETED",
      failure_reason: null,
      submitted_at: "2026-12-01T10:00:00.000000Z",
      started_at: "2026-12-01T10:01:00.000000Z",
      terminal_at: "2026-12-01T10:02:00.000000Z",
    };
    vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      return url.endsWith(`/api/v1/jobs/${jobId}`)
        ? new Response(JSON.stringify(response), { status: 200 })
        : new Response(JSON.stringify({ items: [response], next_cursor: null }), { status: 200 });
    }));
    window.location.hash = `#/jobs/${jobId}`;
    const { user } = setup({}, "CLIENT");
    fillAndSubmit(user.loginName);

    expect(await screen.findByRole("heading", { name: "Chi tiết Job" })).toBeInTheDocument();
    expect(await screen.findByText(jobId, { selector: ".job-detail code" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Lịch sử Job" })).toHaveAttribute("href", "#/history");
  });

  it("asks for both fields without calling the API", () => {
    const { api } = setup();
    fillAndSubmit(" \t ", PASSWORD);
    expect(screen.getByRole("alert")).toHaveTextContent("Vui lòng nhập tên đăng nhập và mật khẩu.");
    fillAndSubmit("demo_client_01", "");
    expect(screen.getByRole("alert")).toHaveTextContent("Vui lòng nhập tên đăng nhập và mật khẩu.");
    expect(api.login).not.toHaveBeenCalled();
  });

  it("shows the generic credential message, clears the password and logs nothing", async () => {
    const consoleSpies = (["log", "info", "warn", "error", "debug"] as const).map((name) => vi.spyOn(console, name));
    setup({ login: vi.fn().mockRejectedValue(new AuthApiError("INVALID_CREDENTIALS", 401)) });
    fillAndSubmit("demo_client_01");
    expect(await screen.findByRole("alert")).toHaveTextContent("Tên đăng nhập hoặc mật khẩu không đúng.");
    expect(screen.getByLabelText("Mật khẩu")).toHaveValue("");
    expect(screen.getByLabelText("Tên đăng nhập")).toHaveValue("demo_client_01");
    expect(document.body.textContent).not.toContain(PASSWORD);
    consoleSpies.forEach((spy) => expect(spy).not.toHaveBeenCalled());
  });

  it.each([
    ["INVALID_JSON", 400, "Yêu cầu không hợp lệ. Hãy tải lại trang và thử lại."],
    ["PAYLOAD_TOO_LARGE", 413, "Thông tin nhập quá dài."],
    ["VALIDATION_ERROR", 422, "Vui lòng nhập tên đăng nhập và mật khẩu hợp lệ."],
    ["DEPENDENCY_UNAVAILABLE", 503, "Dịch vụ tạm thời chưa sẵn sàng. Hãy thử lại sau."],
    ["NETWORK_ERROR", 0, "Không kết nối được máy chủ. Kiểm tra mạng và thử lại."],
    ["SIGN_IN_EXPIRED", 0, "Phiên đăng nhập đã hết hạn trước khi hoàn tất. Vui lòng đăng nhập lại."],
    ["INVALID_RESPONSE", 502, "Không thể xử lý yêu cầu lúc này."],
  ])("shows the fixed message for %s", async (code, status, message) => {
    setup({ login: vi.fn().mockRejectedValue(new AuthApiError(code, status)) });
    fillAndSubmit("demo_client_01");
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("button", { name: "Đăng nhập" })).toBeEnabled();
  });

  it("explains a sign-in that /me could not confirm", async () => {
    setup({ me: vi.fn().mockRejectedValue(new AuthApiError("UNAUTHORIZED", 401)) });
    fillAndSubmit("demo_client_01");
    expect(await screen.findByRole("alert")).toHaveTextContent("Không xác nhận được tài khoản. Vui lòng đăng nhập lại.");
    expect(screen.queryByRole("button", { name: "Đăng xuất" })).not.toBeInTheDocument();
  });

  it("gives up on a hanging Login after the timeout", async () => {
    vi.useFakeTimers();
    const hang = vi.fn((_name: string, _password: string, signal?: AbortSignal) => new Promise<LoginResult>((_, reject) => {
      signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    }));
    setup({ login: hang });
    fillAndSubmit("demo_client_01");
    expect(screen.getByRole("button", { name: "Đang đăng nhập…" })).toBeDisabled();
    await act(async () => { await vi.advanceTimersByTimeAsync(SIGN_IN_TIMEOUT_MS); });
    expect(screen.getByRole("alert")).toHaveTextContent("Máy chủ không phản hồi. Vui lòng thử lại.");
    expect(screen.getByRole("button", { name: "Đăng nhập" })).toBeEnabled();
  });

  it("lets the user cancel a pending Login without an error", async () => {
    const hang = vi.fn((_name: string, _password: string, signal?: AbortSignal) => new Promise<LoginResult>((_, reject) => {
      signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    }));
    setup({ login: hang });
    fillAndSubmit("demo_client_01");
    fireEvent.click(screen.getByRole("button", { name: "Hủy" }));
    expect(await screen.findByRole("button", { name: "Đăng nhập" })).toBeEnabled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy" })).not.toBeInTheDocument();
  });

  it("does not show raw text from an unexpected error", async () => {
    setup({ login: vi.fn().mockRejectedValue(new Error(`boom ${PASSWORD}`)) });
    fillAndSubmit("demo_client_01");
    expect(await screen.findByRole("alert")).toHaveTextContent("Không thể đăng nhập lúc này.");
    expect(document.body.textContent).not.toContain(PASSWORD);
  });

  it("disables the form while signing in", async () => {
    let finish!: () => void;
    const user = account("CLIENT");
    setup({
      login: vi.fn(() => new Promise<LoginResult>((resolve) => {
        finish = () => resolve({ accessToken: TOKEN, expiresInSeconds: 900, user });
      })),
    });
    fillAndSubmit(user.loginName);
    expect(screen.getByRole("button", { name: "Đang đăng nhập…" })).toBeDisabled();
    expect(screen.getByLabelText("Tên đăng nhập")).toBeDisabled();
    await act(async () => finish());
    expect(await screen.findByRole("button", { name: "Đăng xuất" })).toBeInTheDocument();
  });

  it("returns to Login with a notice when the session expires", async () => {
    vi.useFakeTimers();
    const { user } = setup();
    fillAndSubmit(user.loginName);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByRole("button", { name: "Đăng xuất" })).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(900_000); });
    expect(screen.getByRole("status")).toHaveTextContent("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
  });

  it("returns to Login when another API client reports 401", async () => {
    const { session, user } = setup();
    fillAndSubmit(user.loginName);
    await screen.findByRole("button", { name: "Đăng xuất" });
    act(() => session.handleUnauthorized(TOKEN));
    expect(screen.getByRole("status")).toHaveTextContent("Phiên đăng nhập không còn hợp lệ.");
    expect(session.getAccessToken()).toBeNull();
  });
});
