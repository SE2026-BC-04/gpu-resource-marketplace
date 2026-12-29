import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { JobsApiError } from "../../api/jobs";
import type { JobResponse, JobsApi } from "../../api/jobs";
import { fakeApi, sample } from "../listings/__tests__/fixtures";
import { WorkerDashboard } from "./WorkerDashboard";

const JOB: JobResponse = {
  id: "33333333-3333-4333-8333-333333333331",
  listing_id: "22222222-2222-4222-8222-222222222222",
  gpu_count: 2,
  duration_seconds: 120,
  status: "RUNNING",
  failure_reason: null,
  submitted_at: "2026-12-01T10:00:00.000000Z",
  started_at: "2026-12-01T10:01:00.000000Z",
  terminal_at: null,
};

function jobsApi(listJobs: JobsApi["listJobs"]): JobsApi {
  return { listJobs, getJob: vi.fn(), getSignedResult: vi.fn(), submitJob: vi.fn(), cancelJob: vi.fn() };
}

afterEach(cleanup);

describe("WorkerDashboard", () => {
  it("summarises only the Worker's own Listings and assigned Jobs", async () => {
    const listings = fakeApi();
    vi.mocked(listings.list).mockResolvedValue({
      items: [sample(), sample({ id: "44444444-4444-4444-8444-444444444444", status: "PAUSED", accepting_jobs: false, total_gpu_count: 4 })],
      next_cursor: "another-page",
    });
    const listJobs = vi.fn<JobsApi["listJobs"]>().mockResolvedValue({ items: [JOB], next_cursor: null });
    render(<WorkerDashboard jobsApi={jobsApi(listJobs)} listingsApi={listings} />);

    expect(await screen.findByRole("link", { name: `Xem chi tiết Job ${JOB.id}` })).toHaveAttribute("href", `#/jobs/${JOB.id}`);
    await waitFor(() => expect(screen.getByRole("group", { name: "Số liệu Worker đã tải" })).toHaveTextContent(
      "Listing đang hoạt động1Tổng GPU12Job được giao1Uy tín (tỷ lệ thành công)70,00%",
    ));
    expect(listings.list).toHaveBeenCalledWith({ scope: "mine", limit: 20 }, expect.any(AbortSignal));
    expect(listJobs).toHaveBeenCalledWith({ scope: "assigned", limit: 20 }, expect.any(AbortSignal));
    expect(within(screen.getByRole("list", { name: "Listing đã đăng" })).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Quản lý Listing" })).toHaveAttribute("href", "#/listings?scope=mine");
  });

  it("summarises active assigned work and sends records to separate local views", async () => {
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [], next_cursor: null })
      .mockResolvedValueOnce({ items: [JOB], next_cursor: null });
    render(<WorkerDashboard activeJobsOnly jobsApi={jobsApi(listJobs)} listingsApi={fakeApi()} />);

    await waitFor(() => expect(screen.getByRole("group", { name: "Số liệu Worker đã tải" })).toHaveTextContent("Job đang hoạt động1"));
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope: "assigned", limit: 20, status: "QUEUED" }, expect.any(AbortSignal));
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "assigned", limit: 20, status: "RUNNING" }, expect.any(AbortSignal));
    expect(screen.queryByRole("list", { name: "Job được giao gần đây" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Xem Job đang hoạt động" })).toHaveAttribute("href", "#/jobs");
    expect(screen.getByRole("link", { name: "Xem lịch sử Job" })).toHaveAttribute("href", "#/history");
  });
  it("keeps Listings visible when Jobs fail, shows no invented number and reloads both on demand", async () => {
    const listings = fakeApi();
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockRejectedValueOnce(new JobsApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    render(<WorkerDashboard jobsApi={jobsApi(listJobs)} listingsApi={listings} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Dịch vụ tạm thời chưa sẵn sàng.");
    expect(await screen.findByText("A100 simulated")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Số liệu Worker đã tải" })).toHaveTextContent("Job được giao--");

    fireEvent.click(screen.getByRole("button", { name: "Làm mới" }));
    expect(await screen.findByText("Chưa có Job được giao")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(listings.list).toHaveBeenCalledTimes(2);
  });
});
