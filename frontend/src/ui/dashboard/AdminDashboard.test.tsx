import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdminDashboard } from "./AdminDashboard";
import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
import type { ApiReadiness } from "../../api/client";

const counts: AdminDashboardCounts = {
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

const readiness: ApiReadiness = { status: "ready", components: { database: "ok", callback_cleanup: "ok" } };

function readinessApi(result: Promise<ApiReadiness> = Promise.resolve(readiness)) {
  return vi.fn((_signal?: AbortSignal) => result);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AdminDashboard", () => {
  it("shows exactly the server-provided nine counts and labels retained Job counts", async () => {
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(counts) };
    render(<AdminDashboard api={api} readinessApi={readinessApi()} />);

    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    expect(await screen.findByText("API báo sẵn sàng.")).toBeInTheDocument();
    expect(screen.getByText("12.000")).toBeInTheDocument();
    expect(screen.getByText("11.998")).toBeInTheDocument();
    expect(screen.getAllByRole("group", { name: "Số liệu tổng hợp của hệ thống" })).toHaveLength(1);
    expect(screen.getAllByTestId("admin-dashboard-count")).toHaveLength(9);
    expect(screen.getByText(/Số Job hoàn thành và thất bại tính trên các Job còn lưu/)).toBeInTheDocument();
  });

  it("shows the actual not-ready projection separately from the nine-field dashboard DTO", async () => {
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(counts) };
    const actualReadiness: ApiReadiness = {
      status: "not_ready",
      components: { database: "ok", auth_schema: "unavailable" },
    };
    render(<AdminDashboard api={api} readinessApi={readinessApi(Promise.resolve(actualReadiness))} />);

    expect(await screen.findByText("API báo chưa sẵn sàng.")).toBeInTheDocument();
    const reported = within(screen.getByRole("list", { name: "Thành phần API có báo trạng thái" })).getAllByRole("listitem");
    expect(reported.map((item) => item.textContent)).toEqual(["DatabaseSẵn sàng", "Lược đồ xác thựcKhông khả dụng"]);
    const unreported = within(screen.getByRole("list", { name: "Thành phần chưa có nguồn trạng thái" })).getAllByRole("listitem");
    expect(unreported).toHaveLength(3);
    for (const item of unreported) expect(item).toHaveTextContent("Chưa có nguồn dữ liệu");
    expect(screen.getAllByTestId("admin-dashboard-count")).toHaveLength(9);
    expect(await screen.findByText("12.000")).toBeInTheDocument();
  });

  it("isolates a readiness read failure from valid aggregate counts and retries it explicitly", async () => {
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(counts) };
    const readReadiness = vi.fn()
      .mockRejectedValueOnce(new Error("private readiness detail"))
      .mockResolvedValueOnce(readiness);
    render(<AdminDashboard api={api} readinessApi={readReadiness} />);

    expect(await screen.findByRole("alert", { name: "Không đọc được trạng thái API" })).toHaveTextContent(
      "Thông tin sẵn sàng tạm thời chưa khả dụng.",
    );
    expect(await screen.findByText("12.000")).toBeInTheDocument();
    expect(screen.queryByText("private readiness detail")).not.toBeInTheDocument();

    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Thử lại trạng thái" })));
    expect(await screen.findByText("API báo sẵn sàng.")).toBeInTheDocument();
    expect(readReadiness).toHaveBeenCalledTimes(2);
    expect(api.read).toHaveBeenCalledTimes(1);
  });

  it("does not render fallback zeros after a failed read and supports explicit retry", async () => {
    const api: AdminDashboardApi = {
      read: vi.fn().mockRejectedValueOnce(new Error("private backend detail")).mockResolvedValueOnce(counts),
    };
    render(<AdminDashboard api={api} readinessApi={readinessApi()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Số liệu tổng quan tạm thời chưa khả dụng.");
    expect(screen.queryByTestId("admin-dashboard-count")).not.toBeInTheDocument();
    expect(screen.queryByText("private backend detail")).not.toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Thử lại" })));
    expect(await screen.findByText("12.000")).toBeInTheDocument();
    expect(api.read).toHaveBeenCalledTimes(2);
  });
});
