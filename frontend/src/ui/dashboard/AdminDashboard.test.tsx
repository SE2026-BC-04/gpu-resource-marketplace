import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdminDashboard } from "./AdminDashboard";
import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
import type { ApiReadiness } from "../../api/client";
import type { JobResponse, JobsApi } from "../../api/jobs";
import type { Listing, ListingsApi } from "../../api/listings";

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

const listing: Listing = {
  id: "11111111-1111-4111-8111-111111111111",
  worker: {
    id: "22222222-2222-4222-8222-222222222222",
    display_name: "Worker demo 01",
    reputation: { successful_jobs: 4, worker_fault_jobs: 1, success_rate: "0.8000" },
  },
  gpu_model: "NVIDIA RTX 4090",
  vram_gb: 24,
  total_gpu_count: 2,
  allocated_gpu_count: 1,
  available_gpu_count: 1,
  status: "ACTIVE",
  accepting_jobs: true,
  mock_price_per_hour: "2.50",
  created_at: "2026-12-25T10:00:00.000000Z",
  updated_at: "2026-12-25T10:00:00.000000Z",
};

const job: JobResponse = {
  id: "33333333-3333-4333-8333-333333333333",
  listing_id: listing.id,
  worker_id: listing.worker.id,
  gpu_count: 1,
  duration_seconds: 60,
  status: "FAILED",
  failure_reason: "JOB_FAULT",
  submitted_at: "2026-12-25T10:00:00.000000Z",
  started_at: "2026-12-25T10:00:01.000000Z",
  terminal_at: "2026-12-25T10:00:02.000000Z",
};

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
    const summary = screen.getByRole("group", { name: "Số liệu tổng hợp của hệ thống" });
    expect(within(summary).getByText("12.000")).toBeInTheDocument();
    expect(within(summary).getByText("11.998")).toBeInTheDocument();
    expect(screen.getAllByRole("group", { name: "Số liệu tổng hợp của hệ thống" })).toHaveLength(1);
    expect(screen.getAllByTestId("admin-dashboard-count")).toHaveLength(9);
    expect(screen.getByRole("img", { name: /Tỷ trọng Job theo trạng thái/ })).toHaveAttribute("class", "fx-donut");
    expect(screen.getByRole("img", { name: /Tỷ trọng kết quả đã ký/ })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Biểu đồ cột số Job theo trạng thái" })).toHaveTextContent("Hoàn thành");
    expect(screen.getByRole("list", { name: "Biểu đồ cột số Worker và Listing" })).toHaveTextContent("Listing");
    expect(screen.getByText(/Số Job hoàn thành và thất bại tính trên các Job còn lưu/)).toBeInTheDocument();
  });

  it("renders an empty donut as zero without inventing a distribution", async () => {
    const empty: AdminDashboardCounts = {
      worker_count: 0, listing_count: 0, queued_jobs: 0, running_jobs: 0, completed_jobs: 0,
      failed_jobs: 0, accepted_signed_results: 0, rejected_inbox_results: 0, open_disputes: 0,
    };
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(empty) };
    render(<AdminDashboard api={api} readinessApi={readinessApi()} />);

    expect(await screen.findByRole("img", { name: /Tổng 0 Job/ })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Tổng 0 Kết quả/ })).toBeInTheDocument();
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
    expect(within(screen.getByRole("group", { name: "Số liệu tổng hợp của hệ thống" })).getByText("12.000")).toBeInTheDocument();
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
    expect(within(screen.getByRole("group", { name: "Số liệu tổng hợp của hệ thống" })).getByText("12.000")).toBeInTheDocument();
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
    expect(within(screen.getByRole("group", { name: "Số liệu tổng hợp của hệ thống" })).getByText("12.000")).toBeInTheDocument();
    expect(api.read).toHaveBeenCalledTimes(2);
  });

  it("links each local Job metric to the corresponding filtered page without a second Job list or duplicate chart", async () => {
    const listJobs = vi.fn();
    render(<AdminDashboard
      activeJobsOnly
      api={{ read: vi.fn().mockResolvedValue(counts) }}
      readinessApi={readinessApi()}
      jobsApi={{ listJobs } as unknown as JobsApi}
    />);

    for (const [name, href] of [
      [/Job đang chờ/, "#/jobs?status=QUEUED"],
      [/Job đang chạy/, "#/jobs?status=RUNNING"],
      [/Job hoàn thành/, "#/history?status=COMPLETED"],
      [/Job thất bại/, "#/history?status=FAILED"],
    ] as const) {
      expect(await screen.findByRole("link", { name })).toHaveAttribute("href", href);
    }
    expect(screen.queryByRole("img", { name: /Biểu đồ cột số Job theo trạng thái/ })).not.toBeInTheDocument();
    expect(listJobs).not.toHaveBeenCalled();
  });
  it("opens live Worker and Job details from the metric cards", async () => {
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(counts) };
    const listingList = vi.fn().mockResolvedValue({ items: [listing], next_cursor: null });
    const jobsList = vi.fn().mockResolvedValue({ items: [job], next_cursor: null });
    const listingsApi = { list: listingList } as unknown as ListingsApi;
    const jobsApi = { listJobs: jobsList } as unknown as JobsApi;
    render(<AdminDashboard api={api} readinessApi={readinessApi()} listingsApi={listingsApi} jobsApi={jobsApi} />);

    const workerCard = await screen.findByRole("button", { name: /Worker/ });
    expect(screen.getAllByTestId("admin-dashboard-count")).toHaveLength(9);
    expect(screen.getAllByTestId("admin-dashboard-count").every((card) => card.tagName === "BUTTON")).toBe(true);
    fireEvent.click(workerCard);
    expect(await screen.findByText("Worker demo 01")).toBeInTheDocument();
    expect(screen.getByText("Có Listing nhận Job")).toBeInTheDocument();
    expect(listingList).toHaveBeenCalledWith({ scope: "all", limit: 100 }, expect.any(AbortSignal));

    fireEvent.click(screen.getByRole("button", { name: /Job thất bại/ }));
    expect(await screen.findByRole("link", { name: job.id })).toHaveAttribute("href", `#/jobs/${job.id}`);
    expect(jobsList).toHaveBeenCalledWith({ scope: "all", status: "FAILED", limit: 100 }, expect.any(AbortSignal));

    fireEvent.click(screen.getByRole("button", { name: /Kết quả bị từ chối/ }));
    expect(await screen.findByText(/chưa có API danh sách chi tiết cho ô này/)).toBeInTheDocument();
  });
});
