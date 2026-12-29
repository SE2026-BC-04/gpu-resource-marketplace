import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AuthUser } from "../../api/auth";
import { JobsApiError } from "../../api/jobs";
import type { JobCollectionResponse, JobResponse, JobsApi } from "../../api/jobs";
import { ClientDashboard } from "./ClientDashboard";

const CLIENT: AuthUser = { id: "8bf66294-daf8-42fa-a167-50a3a43b7b66", loginName: "client-one", role: "CLIENT" };

afterEach(cleanup);

function job(id: string, status: JobResponse["status"]): JobResponse {
  return {
    id,
    listing_id: "11111111-1111-4111-8111-111111111111",
    worker_id: "22222222-2222-4222-8222-222222222222",
    gpu_count: 2,
    duration_seconds: 120,
    status,
    failure_reason: status === "FAILED" ? "JOB_FAULT" : null,
    submitted_at: "2026-12-01T10:00:00.000000Z",
    started_at: status === "RUNNING" || status === "COMPLETED" || status === "FAILED" ? "2026-12-01T10:01:00.000000Z" : null,
    terminal_at: status === "COMPLETED" || status === "FAILED" || status === "CANCELLED" ? "2026-12-01T10:03:00.000000Z" : null,
  };
}

function apiWith(listJobs: JobsApi["listJobs"]): JobsApi {
  return {
    listJobs,
    getJob: vi.fn(),
    getSignedResult: vi.fn(),
    submitJob: vi.fn(),
    cancelJob: vi.fn(),
  };
}

describe("ClientDashboard", () => {
  it("shows role-scoped loaded Job counts, recent activity and honest pagination scope", async () => {
    const jobs = [job("33333333-3333-4333-8333-333333333331", "QUEUED"), job("33333333-3333-4333-8333-333333333332", "RUNNING"), job("33333333-3333-4333-8333-333333333333", "COMPLETED"), job("33333333-3333-4333-8333-333333333334", "FAILED"), job("33333333-3333-4333-8333-333333333335", "CANCELLED")];
    const api = apiWith(vi.fn().mockResolvedValue({ items: jobs, next_cursor: "opaque-next" } satisfies JobCollectionResponse));

    render(<ClientDashboard api={api} user={CLIENT} />);

    expect(await screen.findByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
    expect(api.listJobs).toHaveBeenCalledWith({ scope: "mine", limit: 20 }, expect.any(AbortSignal));
    const counts = screen.getByRole("group", { name: "Số Job đã tải theo trạng thái" });
    for (const label of ["Đang chờ", "Đang chạy", "Hoàn thành", "Thất bại", "Đã hủy"]) {
      expect(counts).toHaveTextContent(new RegExp(`${label}\\s*1`));
    }
    expect(screen.getByText(/chỉ tính trên 5 Job đã tải/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Xem chi tiết Job 33333333-3333-4333-8333-333333333331" })).toHaveAttribute("href", "#/jobs/33333333-3333-4333-8333-333333333331");
    expect(screen.getByRole("link", { name: "Xem lịch sử Job" })).toHaveAttribute("href", "#/history");
    expect(screen.queryByText(/doanh thu|số dư|mức sử dụng GPU/i)).not.toBeInTheDocument();
  });

  it("keeps loading and empty states truthful, then permits a retry after a safe error", async () => {
    let finish!: (value: JobCollectionResponse) => void;
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockRejectedValueOnce(new JobsApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    render(<ClientDashboard api={apiWith(listJobs)} user={CLIENT} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Dịch vụ tạm thời chưa sẵn sàng.");
    fireEvent.click(screen.getByRole("button", { name: "Tải lại Job" }));
    expect(await screen.findByText("Đang tải Job của bạn…")).toBeInTheDocument();
    await act(async () => finish({ items: [], next_cursor: null }));
    expect(await screen.findByText("Bạn chưa có Job nào")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Khám phá Chợ GPU" })).toHaveAttribute("href", "#/listings");
  });

  it("does not display a stale response after the authenticated identity changes", async () => {
    const pending: Array<(value: JobCollectionResponse) => void> = [];
    const listJobs = vi.fn<JobsApi["listJobs"]>(() => new Promise((resolve) => pending.push(resolve)));
    const view = render(<ClientDashboard api={apiWith(listJobs)} user={CLIENT} />);
    const nextUser: AuthUser = { ...CLIENT, id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: "client-two" };
    view.rerender(<ClientDashboard api={apiWith(listJobs)} user={nextUser} />);

    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1]({ items: [job("33333333-3333-4333-8333-333333333337", "COMPLETED")], next_cursor: null }));
    expect(await screen.findByText("33333333-3333-4333-8333-333333333337")).toBeInTheDocument();
    await act(async () => pending[0]({ items: [job("33333333-3333-4333-8333-333333333338", "FAILED")], next_cursor: null }));
    expect(screen.queryByText("33333333-3333-4333-8333-333333333338")).not.toBeInTheDocument();
  });

  it("refreshes the current role-scoped Job snapshot on demand", async () => {
    const first = job("33333333-3333-4333-8333-333333333341", "QUEUED");
    const refreshed = job("33333333-3333-4333-8333-333333333342", "RUNNING");
    const pending: Array<(page: JobCollectionResponse) => void> = [];
    const listJobs = vi.fn<JobsApi["listJobs"]>(() => new Promise((resolve) => pending.push(resolve)));
    const api = apiWith(listJobs);

    render(<ClientDashboard api={api} user={CLIENT} />);

    const refresh = screen.getByRole("button", { name: "Làm mới Job" });
    expect(refresh).toBeDisabled();
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => pending[0]({ items: [first], next_cursor: "opaque-next" }));
    expect(await screen.findByRole("link", { name: `Xem chi tiết Job ${first.id}` })).toBeInTheDocument();
    expect(refresh).toBeEnabled();

    fireEvent.click(refresh);
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(refresh).toBeDisabled();
    fireEvent.click(refresh);
    expect(listJobs).toHaveBeenCalledTimes(2);
    await act(async () => pending[1]({ items: [refreshed], next_cursor: null }));

    expect(await screen.findByRole("link", { name: `Xem chi tiết Job ${refreshed.id}` })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: `Xem chi tiết Job ${first.id}` })).not.toBeInTheDocument();
    expect(listJobs).toHaveBeenCalledTimes(2);
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "mine", limit: 20 }, expect.any(AbortSignal));
  });

  it("loads and refreshes the actual linked wallet balance without treating a completed job as wallet state", async () => {
    const api = apiWith(vi.fn().mockResolvedValue({ items: [], next_cursor: null }));
    const wallet = { address: "0x1234567890123456789012345678901234567890", balanceBaseUnits: "83750000000000000000" };
    const readWallet = vi.fn().mockResolvedValueOnce(wallet).mockResolvedValueOnce({ ...wallet, balanceBaseUnits: "78750000000000000000" });
    render(<ClientDashboard api={api} user={CLIENT} readWallet={readWallet} />);

    expect(await screen.findByText("83,75 FXTC")).toBeInTheDocument();
    expect(screen.getByText("Đã liên kết")).toBeInTheDocument();
    expect(screen.queryByText("Chờ backend")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Làm mới ví" }));
    expect(await screen.findByText("78,75 FXTC")).toBeInTheDocument();
    expect(readWallet).toHaveBeenCalledTimes(2);
  });

  it("distinguishes an unlinked wallet from a failed balance read", async () => {
    const api = apiWith(vi.fn().mockResolvedValue({ items: [], next_cursor: null }));
    const readWallet = vi.fn().mockResolvedValueOnce(null).mockRejectedValueOnce(new Error("Anvil offline"));
    render(<ClientDashboard api={api} user={CLIENT} readWallet={readWallet} />);

    expect(await screen.findByText("Chưa liên kết")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Làm mới ví" }));
    expect(await screen.findByText("Tạm gián đoạn")).toBeInTheDocument();
    expect(screen.queryByText("Số dư khả dụng")).not.toBeInTheDocument();
  });});
