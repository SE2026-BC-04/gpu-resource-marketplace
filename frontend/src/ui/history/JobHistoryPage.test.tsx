import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AuthUser } from "../../api/auth";
import type { JobCollectionResponse, JobResponse, JobsApi } from "../../api/jobs";
import { DisputesApiError } from "../../api/disputes";
import type { DisputeReadResponse, DisputesApi } from "../../api/disputes";
import { config } from "../../config";
import { setLocalJobName } from "../jobs/localJobLabels";
import { JobHistoryPage } from "./JobHistoryPage";

const CLIENT: AuthUser = { id: "8bf66294-daf8-42fa-a167-50a3a43b7b66", loginName: "client-one", role: "CLIENT" };

afterEach(cleanup);

function job(id: string, status: JobResponse["status"]): JobResponse {
  return {
    id,
    listing_id: "11111111-1111-4111-8111-111111111111",
    gpu_count: 1,
    duration_seconds: 60,
    status,
    failure_reason: status === "FAILED" ? "WORKER_FAULT" : null,
    submitted_at: "2026-12-01T10:00:00.000000Z",
    started_at: status === "COMPLETED" || status === "FAILED" ? "2026-12-01T10:01:00.000000Z" : null,
    terminal_at: status === "COMPLETED" || status === "FAILED" || status === "CANCELLED" ? "2026-12-01T10:03:00.000000Z" : null,
  };
}

function apiWith(listJobs: JobsApi["listJobs"]): JobsApi {
  return { listJobs, getJob: vi.fn(), getSignedResult: vi.fn(), submitJob: vi.fn(), cancelJob: vi.fn() };
}

function disputesApiWith(
  getForJob: DisputesApi["getForJob"] = vi.fn(),
  fileForJob: DisputesApi["fileForJob"] = vi.fn(),
): DisputesApi {
  return { getForJob, fileForJob };
}

function dispute(jobId: string, overrides: Partial<DisputeReadResponse> = {}): DisputeReadResponse {
  return {
    id: "44444444-4444-4444-8444-444444444444",
    job_id: jobId,
    status: "OPEN",
    decision: null,
    reason: "Capacity was not available",
    filed_at: "2026-12-01T10:02:00.000000Z",
    resolved_at: null,
    decision_reason: null,
    ...overrides,
  };
}

describe("JobHistoryPage", () => {
  it("starts a linked Admin history view with its terminal filter", async () => {
    const failed = job("33333333-3333-4333-8333-333333333398", "FAILED");
    const listJobs = vi.fn().mockResolvedValue({ items: [failed], next_cursor: null });
    render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApiWith()}
      user={{ ...CLIENT, role: "ADMIN" }} initialFilter="FAILED" />);

    expect(await screen.findByRole("link", { name: "Xem chi tiết Job " + failed.id })).toHaveAttribute("href", "#/jobs/" + failed.id);
    expect(screen.getByLabelText("Lọc lịch sử theo trạng thái")).toHaveValue("FAILED");
    expect(listJobs).toHaveBeenCalledWith({ scope: "all", limit: 20, status: "FAILED" }, expect.any(AbortSignal));
  });

  it("shows local demo titles and reveals the raw Job ID only through the detail link", async () => {
    const originalDemoFlag = config.localDemoAccountsEnabled;
    config.localDemoAccountsEnabled = true;
    const seeded = job("173ab93f-7df9-4df0-b3fe-80304f34c0cb", "FAILED");
    const named = job("33333333-3333-4333-8333-333333333399", "COMPLETED");
    const legacy = job("33333333-3333-4333-8333-333333333398", "COMPLETED");
    setLocalJobName(named.id, "Kiểm thử ảnh riêng");
    try {
      const list = vi.fn().mockResolvedValue({ items: [seeded, named, legacy], next_cursor: null });
      render(<JobHistoryPage api={apiWith(list)} disputesApi={disputesApiWith()} user={CLIENT} />);

      const seededLink = await screen.findByRole("link", { name: "Xem chi tiết: Kiểm tra tải GPU kéo dài" });
      expect(seededLink).toHaveAttribute("href", "#/jobs/" + seeded.id);
      expect(screen.getByRole("link", { name: "Xem chi tiết: Kiểm thử ảnh riêng" })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Xem chi tiết: Thuê 1 GPU · 60 giây" })).toBeInTheDocument();
      expect(screen.queryByText(seeded.id)).not.toBeInTheDocument();
      expect(screen.queryByText("Listing " + seeded.listing_id)).not.toBeInTheDocument();

      fireEvent.change(screen.getByRole("searchbox", { name: "Tìm tên lượt thuê đã tải" }), { target: { value: "tải gpu" } });
      expect(seededLink).toBeInTheDocument();
      expect(screen.queryByText("Kiểm thử ảnh riêng")).not.toBeInTheDocument();
    } finally {
      config.localDemoAccountsEnabled = originalDemoFlag;
      setLocalJobName(named.id, "");
    }
  });

  it("uses the server cursor and status filter, searches loaded IDs, and links to safe Job details", async () => {
    const failed = job("33333333-3333-4333-8333-333333333341", "FAILED");
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [failed, job("33333333-3333-4333-8333-333333333342", "RUNNING")], next_cursor: "cursor-2" })
      .mockResolvedValueOnce({ items: [job("33333333-3333-4333-8333-333333333343", "COMPLETED")], next_cursor: null })
      .mockResolvedValueOnce({ items: [failed], next_cursor: null });
    render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApiWith()} user={CLIENT} />);

    expect(await screen.findByRole("heading", { name: "Lịch sử Job" })).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope: "mine", limit: 20 }, expect.any(AbortSignal));
    expect(screen.getByText(failed.id)).toBeInTheDocument();
    expect(screen.queryByText("33333333-3333-4333-8333-333333333342")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Xem chi tiết Job 33333333-3333-4333-8333-333333333341" })).toHaveAttribute("href", `#/jobs/${failed.id}`);

    fireEvent.change(screen.getByLabelText("Tìm mã Job đã tải"), { target: { value: "999" } });
    expect(screen.queryByText(failed.id)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Tìm mã Job đã tải"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Tải thêm lịch sử" }));
    expect(await screen.findByText("33333333-3333-4333-8333-333333333343")).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "mine", limit: 20, cursor: "cursor-2" }, expect.any(AbortSignal));

    fireEvent.change(screen.getByLabelText("Lọc lịch sử theo trạng thái"), { target: { value: "FAILED" } });
    await waitFor(() => expect(listJobs).toHaveBeenNthCalledWith(3, { scope: "mine", limit: 20, status: "FAILED" }, expect.any(AbortSignal)));
  });

  it("shows an explicit loaded-dataset search scope and an empty history state", async () => {
    render(<JobHistoryPage api={apiWith(vi.fn().mockResolvedValue({ items: [job("33333333-3333-4333-8333-333333333344", "QUEUED")], next_cursor: null } satisfies JobCollectionResponse))} disputesApi={disputesApiWith()} user={CLIENT} />);
    expect(await screen.findByText("Chưa có Job hoàn thành, thất bại hoặc đã hủy trong kết quả đã tải.")).toBeInTheDocument();
    expect(screen.getByText(/Tìm kiếm chỉ áp dụng trên dữ liệu đã tải/)).toBeInTheDocument();
  });

  it("keeps the current page while an old identity response resolves late", async () => {
    const pending: Array<(value: JobCollectionResponse) => void> = [];
    const listJobs = vi.fn<JobsApi["listJobs"]>(() => new Promise((resolve) => pending.push(resolve)));
    const disputesApi = disputesApiWith();
    const view = render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={CLIENT} />);
    const nextUser: AuthUser = { ...CLIENT, id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: "client-two" };
    view.rerender(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={nextUser} />);
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1]({ items: [job("33333333-3333-4333-8333-333333333345", "COMPLETED")], next_cursor: null }));
    expect(await screen.findByText("33333333-3333-4333-8333-333333333345")).toBeInTheDocument();
    await act(async () => pending[0]({ items: [job("33333333-3333-4333-8333-333333333346", "FAILED")], next_cursor: null }));
    expect(screen.queryByText("33333333-3333-4333-8333-333333333346")).not.toBeInTheDocument();
  });

  it("does not reveal a pending dispute read after the signed-in Client changes", async () => {
    const completed = job("33333333-3333-4333-8333-333333333358", "COMPLETED");
    let finishDispute!: (value: DisputeReadResponse) => void;
    const getForJob = vi.fn<DisputesApi["getForJob"]>(() => new Promise((resolve) => { finishDispute = resolve; }));
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [completed], next_cursor: null })
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    const disputesApi = disputesApiWith(getForJob);
    const view = render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={CLIENT} />);

    fireEvent.click(await screen.findByRole("button", { name: "Xem trạng thái tranh chấp" }));
    await waitFor(() => expect(getForJob).toHaveBeenCalledWith(completed.id, expect.any(AbortSignal)));
    view.rerender(<JobHistoryPage
      api={apiWith(listJobs)}
      disputesApi={disputesApi}
      user={{ ...CLIENT, id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: "client-two" }}
    />);
    await screen.findByText("Chưa có Job hoàn thành, thất bại hoặc đã hủy trong kết quả đã tải.");

    await act(async () => finishDispute(dispute(completed.id)));
    expect(screen.queryByText(/Hồ sơ tranh chấp đã lưu/)).not.toBeInTheDocument();
    expect(screen.queryByText("Capacity was not available")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem trạng thái tranh chấp" })).not.toBeInTheDocument();
  });

  it("loads and displays only the persisted dispute projection for a Client-owned history Job", async () => {
    const completed = job("33333333-3333-4333-8333-333333333351", "COMPLETED");
    const getForJob = vi.fn<DisputesApi["getForJob"]>().mockResolvedValue(dispute(completed.id));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);

    fireEvent.click(await screen.findByRole("button", { name: "Xem trạng thái tranh chấp" }));
    expect(await screen.findByText(/Hồ sơ tranh chấp đã lưu/)).toBeInTheDocument();
    expect(screen.getByText("Capacity was not available")).toBeInTheDocument();
    expect(screen.getByText("Chưa có quyết định")).toBeInTheDocument();
    expect(getForJob).toHaveBeenCalledWith(completed.id, expect.any(AbortSignal));
  });

  it("lets a Client collapse an expanded dispute read without issuing another request", async () => {
    const completed = job("33333333-3333-4333-8333-333333333359", "COMPLETED");
    const getForJob = vi.fn<DisputesApi["getForJob"]>().mockResolvedValue(dispute(completed.id, {
      status: "RESOLVED",
      decision: "REJECTED",
      resolved_at: "2026-12-01T11:00:00.000000Z",
      decision_reason: "The signed result remains unchanged.",
    }));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);

    fireEvent.click(await screen.findByRole("button", { name: "Xem trạng thái tranh chấp" }));
    expect(await screen.findByText(/Hồ sơ tranh chấp đã lưu/)).toBeInTheDocument();
    const jobRow = screen.getByRole("listitem");
    expect(jobRow.querySelector(".job-status")).toHaveClass("job-status--completed");
    expect(within(jobRow).getByText("Đã giải quyết", { selector: "dd" })).toBeInTheDocument();
    expect(within(jobRow).getByText("Bác bỏ", { selector: "dd" })).toBeInTheDocument();
    expect(within(jobRow).getByRole("link", { name: `Xem chi tiết Job ${completed.id}` })).toHaveAttribute("href", `#/jobs/${completed.id}`);
    const collapse = screen.getByRole("button", { name: "Ẩn trạng thái tranh chấp" });
    expect(collapse).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(collapse);

    expect(screen.getByRole("button", { name: "Xem trạng thái tranh chấp" })).toHaveAttribute("aria-expanded", "false");
    expect(document.getElementById(`job-dispute-${completed.id}`)).toHaveAttribute("hidden");
    expect(getForJob).toHaveBeenCalledTimes(1);
  });

  it("shows an honest no-visible-record state and retries a temporarily unavailable projection", async () => {
    const completed = job("33333333-3333-4333-8333-333333333352", "COMPLETED");
    const getForJob = vi.fn<DisputesApi["getForJob"]>()
      .mockRejectedValueOnce(new DisputesApiError("DISPUTE_NOT_FOUND", 404))
      .mockRejectedValueOnce(new DisputesApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockResolvedValueOnce(dispute(completed.id, { status: "RESOLVED", decision: "UPHELD", resolved_at: "2026-12-01T11:00:00.000000Z" }));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);

    const action = await screen.findByRole("button", { name: "Xem trạng thái tranh chấp" });
    fireEvent.click(action);
    expect(await screen.findByText("Không có hồ sơ tranh chấp nào hiển thị cho Job này.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tải lại trạng thái tranh chấp" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Dịch vụ tranh chấp tạm thời chưa khả dụng.");
    fireEvent.click(screen.getByRole("button", { name: "Thử lại tra cứu tranh chấp" }));
    expect(await screen.findByText("Đã giải quyết", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("Chấp nhận")).toBeInTheDocument();
    expect(getForJob).toHaveBeenCalledTimes(3);
  });

  it("does not let a late dispute response replace the currently selected Job", async () => {
    const firstJob = job("33333333-3333-4333-8333-333333333361", "COMPLETED");
    const secondJob = job("33333333-3333-4333-8333-333333333362", "FAILED");
    const pending = new Map<string, (value: DisputeReadResponse) => void>();
    const getForJob = vi.fn<DisputesApi["getForJob"]>((jobId) => new Promise((resolve) => {
      pending.set(jobId, resolve);
    }));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [firstJob, secondJob], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);

    const firstRow = (await screen.findByRole("link", { name: `Xem chi tiết Job ${firstJob.id}` })).closest("li")!;
    const secondRow = (await screen.findByRole("link", { name: `Xem chi tiết Job ${secondJob.id}` })).closest("li")!;
    fireEvent.click(await within(firstRow).findByRole("button", { name: "Xem trạng thái tranh chấp" }));
    await waitFor(() => expect(pending.has(firstJob.id)).toBe(true));
    fireEvent.click(within(secondRow).getByRole("button", { name: "Xem trạng thái tranh chấp" }));
    await waitFor(() => expect(pending.has(secondJob.id)).toBe(true));

    await act(async () => pending.get(secondJob.id)!(dispute(secondJob.id, { reason: "Current Job dispute" })));
    expect(await screen.findByText("Current Job dispute")).toBeInTheDocument();
    await act(async () => pending.get(firstJob.id)!(dispute(firstJob.id, { reason: "Stale Job dispute" })));

    expect(screen.getByText("Current Job dispute")).toBeInTheDocument();
    expect(screen.queryByText("Stale Job dispute")).not.toBeInTheDocument();
  });

  it("aborts a pending lookup when collapsed and ignores it after reopening the same Job", async () => {
    const completed = job("33333333-3333-4333-8333-333333333364", "COMPLETED");
    const pending: Array<{ signal: AbortSignal; resolve: (value: DisputeReadResponse) => void }> = [];
    const getForJob = vi.fn<DisputesApi["getForJob"]>((_jobId, signal) => new Promise((resolve) => {
      pending.push({ signal: signal!, resolve });
    }));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);
    const row = (await screen.findByRole("link", { name: `Xem chi tiết Job ${completed.id}` })).closest("li")!;
    const panel = document.getElementById(`job-dispute-${completed.id}`)!;

    fireEvent.click(within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" }));
    await waitFor(() => expect(pending).toHaveLength(1));
    expect(within(row).getByRole("button", { name: "Ẩn trạng thái tranh chấp" })).toHaveAttribute("aria-expanded", "true");
    expect(panel).toBeVisible();

    fireEvent.click(within(row).getByRole("button", { name: "Ẩn trạng thái tranh chấp" }));
    expect(pending[0].signal.aborted).toBe(true);
    expect(within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" })).toHaveAttribute("aria-expanded", "false");
    expect(panel).not.toBeVisible();

    fireEvent.click(within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" }));
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(pending[1].signal.aborted).toBe(false);
    expect(getForJob).toHaveBeenCalledTimes(2);
    expect(getForJob).toHaveBeenNthCalledWith(1, completed.id, pending[0].signal);
    expect(getForJob).toHaveBeenNthCalledWith(2, completed.id, pending[1].signal);

    await act(async () => pending[0].resolve(dispute(completed.id, { reason: "Stale collapsed lookup" })));
    expect(within(panel).getByRole("status")).toHaveTextContent("Đang tải hồ sơ tranh chấp");
    expect(screen.queryByText("Stale collapsed lookup")).not.toBeInTheDocument();

    await act(async () => pending[1].resolve(dispute(completed.id, { reason: "Current reopened lookup" })));
    expect(await screen.findByText("Current reopened lookup")).toBeInTheDocument();
    expect(screen.queryByText("Stale collapsed lookup")).not.toBeInTheDocument();
  });

  it("allows the dispute projection to collapse and reopen without losing refresh access", async () => {
    const completed = job("33333333-3333-4333-8333-333333333363", "COMPLETED");
    const getForJob = vi.fn<DisputesApi["getForJob"]>()
      .mockResolvedValueOnce(dispute(completed.id))
      .mockResolvedValueOnce(dispute(completed.id, { status: "RESOLVED", decision: "REJECTED", resolved_at: "2026-12-01T11:00:00.000000Z" }))
      .mockResolvedValueOnce(dispute(completed.id));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(getForJob)}
      user={CLIENT}
    />);
    const row = (await screen.findByRole("link", { name: `Xem chi tiết Job ${completed.id}` })).closest("li")!;

    const toggle = within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(await screen.findByText(/Hồ sơ tranh chấp đã lưu/)).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Ẩn trạng thái tranh chấp" })).toHaveAttribute("aria-expanded", "true");
    const panel = document.getElementById(`job-dispute-${completed.id}`)!;
    expect(panel).not.toHaveAttribute("aria-live");
    expect(within(panel).getAllByRole("status")).toHaveLength(1);

    fireEvent.click(within(panel).getByRole("button", { name: "Tải lại trạng thái tranh chấp" }));
    expect(await within(panel).findByText("Đã giải quyết", { selector: "dd" })).toBeInTheDocument();
    expect(within(panel).getByText("Bác bỏ")).toBeInTheDocument();
    expect(getForJob).toHaveBeenCalledTimes(2);

    fireEvent.click(within(row).getByRole("button", { name: "Ẩn trạng thái tranh chấp" }));
    expect(within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" })).toHaveAttribute("aria-expanded", "false");
    expect(panel).not.toBeVisible();

    fireEvent.click(within(row).getByRole("button", { name: "Xem trạng thái tranh chấp" }));
    expect(await within(panel).findByText(/Hồ sơ tranh chấp đã lưu/)).toBeInTheDocument();
    expect(getForJob).toHaveBeenCalledTimes(3);
  });

  it("does not expose the dispute lookup action to a non-Client role", async () => {
    const worker: AuthUser = { ...CLIENT, role: "WORKER", id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" };
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [job("33333333-3333-4333-8333-333333333353", "FAILED")], next_cursor: null }))}
      disputesApi={disputesApiWith()}
      user={worker}
    />);
    await screen.findByText("33333333-3333-4333-8333-333333333353");
    expect(screen.queryByRole("button", { name: "Xem trạng thái tranh chấp" })).not.toBeInTheDocument();
  });

  it("files an eligible Client dispute and shows only the returned persisted readback", async () => {
    const completed = job("33333333-3333-4333-8333-333333333381", "COMPLETED");
    const getForJob = vi.fn();
    const fileForJob = vi.fn().mockResolvedValue(dispute(completed.id, { reason: "Persisted reason" }));
    const rowData = vi.fn().mockResolvedValue({ items: [completed], next_cursor: null });
    const disputesApi = disputesApiWith(getForJob, fileForJob);
    render(<JobHistoryPage api={apiWith(rowData)} disputesApi={disputesApi} user={CLIENT} />);
    const row = await screen.findByRole("listitem");

    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));
    fireEvent.change(within(row).getByRole("textbox", { name: "Lý do tranh chấp" }), { target: { value: "  My reason  " } });
    fireEvent.click(within(row).getByRole("button", { name: "Gửi tranh chấp" }));

    expect(await within(row).findByText(/Hồ sơ tranh chấp đã lưu/)).toBeInTheDocument();
    expect(within(row).getByText("Persisted reason")).toBeInTheDocument();
    expect(fileForJob).toHaveBeenCalledWith(completed.id, "My reason", expect.any(AbortSignal));
    expect(getForJob).not.toHaveBeenCalled();
  });

  it("allows 600 emoji while enforcing the 1000 Unicode code point limit", async () => {
    const completed = job("33333333-3333-4333-8333-333333333385", "COMPLETED");
    const reason = "🙂".repeat(600);
    const fileForJob = vi.fn().mockResolvedValue(dispute(completed.id, { reason }));
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(vi.fn(), fileForJob)}
      user={CLIENT}
    />);
    const row = await screen.findByRole("listitem");
    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));

    const textbox = within(row).getByRole("textbox", { name: "Lý do tranh chấp" });
    expect(textbox).not.toHaveAttribute("maxlength");
    fireEvent.change(textbox, { target: { value: reason } });
    expect(within(row).getByText("600 / 1000 ký tự")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Gửi tranh chấp" })).toBeEnabled();
    fireEvent.click(within(row).getByRole("button", { name: "Gửi tranh chấp" }));

    expect(await within(row).findByText("Hồ sơ tranh chấp đã lưu. Trạng thái: Đang mở.")).toBeInTheDocument();
    expect(fileForJob).toHaveBeenCalledWith(completed.id, reason, expect.any(AbortSignal));
  });

  it("blocks dispute filing above 1000 Unicode code points", async () => {
    const completed = job("33333333-3333-4333-8333-333333333386", "COMPLETED");
    const fileForJob = vi.fn();
    render(<JobHistoryPage
      api={apiWith(vi.fn().mockResolvedValue({ items: [completed], next_cursor: null }))}
      disputesApi={disputesApiWith(vi.fn(), fileForJob)}
      user={CLIENT}
    />);
    const row = await screen.findByRole("listitem");
    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));
    fireEvent.change(within(row).getByRole("textbox", { name: "Lý do tranh chấp" }), {
      target: { value: "🙂".repeat(1_001) },
    });

    expect(within(row).getByText("1001 / 1000 ký tự")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Gửi tranh chấp" })).toBeDisabled();
    expect(fileForJob).not.toHaveBeenCalled();
  });

  it("does not offer filing for SYSTEM_FAULT, cancelled Jobs, or non-Client roles", async () => {
    const systemFault = { ...job("33333333-3333-4333-8333-333333333382", "FAILED"), failure_reason: "SYSTEM_FAULT" as const };
    const cancelled = job("33333333-3333-4333-8333-333333333383", "CANCELLED");
    const listJobs = vi.fn<JobsApi["listJobs"]>().mockResolvedValue({ items: [systemFault, cancelled], next_cursor: null });
    const disputesApi = disputesApiWith();
    const clientView = render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={CLIENT} />);
    await screen.findByText(systemFault.id);
    expect(screen.queryByRole("button", { name: "Mở tranh chấp" })).not.toBeInTheDocument();

    clientView.rerender(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={{ ...CLIENT, role: "WORKER" }} />);
    await screen.findByText(systemFault.id);
    expect(screen.queryByRole("button", { name: "Mở tranh chấp" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem trạng thái tranh chấp" })).not.toBeInTheDocument();
  });

  it("does not blindly retry a filing after an ambiguous dependency outcome", async () => {
    const completed = job("33333333-3333-4333-8333-333333333384", "COMPLETED");
    const getForJob = vi.fn().mockRejectedValue(new DisputesApiError("DISPUTE_NOT_FOUND", 404));
    const fileForJob = vi.fn().mockRejectedValue(new DisputesApiError("DEPENDENCY_UNAVAILABLE", 503));
    const rowData = vi.fn().mockResolvedValue({ items: [completed], next_cursor: null });
    const disputesApi = disputesApiWith(getForJob, fileForJob);
    render(<JobHistoryPage api={apiWith(rowData)} disputesApi={disputesApi} user={CLIENT} />);
    const row = await screen.findByRole("listitem");

    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));
    fireEvent.change(within(row).getByRole("textbox", { name: "Lý do tranh chấp" }), { target: { value: "My reason" } });
    fireEvent.click(within(row).getByRole("button", { name: "Gửi tranh chấp" }));
    expect(await within(row).findByText(/Hãy xem trạng thái tranh chấp trước khi thử lại/)).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Ẩn trạng thái tranh chấp" })).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Gửi tranh chấp" })).not.toBeInTheDocument();
    await within(row).findByText("Không có hồ sơ tranh chấp nào hiển thị cho Job này.");
    expect(getForJob).toHaveBeenCalledWith(completed.id, expect.any(AbortSignal));
    expect(fileForJob).toHaveBeenCalledTimes(1);
  });

  it("reads an existing dispute after a definitive duplicate refusal and blocks another POST", async () => {
    const completed = job("33333333-3333-4333-8333-333333333386", "COMPLETED");
    const getForJob = vi.fn().mockResolvedValue(dispute(completed.id, { reason: "Earlier filing" }));
    const fileForJob = vi.fn().mockRejectedValue(new DisputesApiError("DISPUTE_ALREADY_EXISTS", 409));
    const rowData = vi.fn().mockResolvedValue({ items: [completed], next_cursor: null });
    render(<JobHistoryPage api={apiWith(rowData)} disputesApi={disputesApiWith(getForJob, fileForJob)} user={CLIENT} />);
    const row = await screen.findByRole("listitem");
    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));
    fireEvent.change(within(row).getByRole("textbox", { name: "Lý do tranh chấp" }), { target: { value: "Retry reason" } });
    fireEvent.click(within(row).getByRole("button", { name: "Gửi tranh chấp" }));

    expect(await within(row).findByText("Earlier filing")).toBeInTheDocument();
    expect(getForJob).toHaveBeenCalledWith(completed.id, expect.any(AbortSignal));
    expect(within(row).queryByRole("button", { name: "Gửi tranh chấp" })).not.toBeInTheDocument();
    expect(within(row).getByRole("textbox", { name: "Lý do tranh chấp" })).toBeDisabled();
    expect(fileForJob).toHaveBeenCalledTimes(1);
  });

  it("suppresses a completed filing response after the Client session changes", async () => {
    const completed = job("33333333-3333-4333-8333-333333333385", "COMPLETED");
    let finishFiling!: (value: DisputeReadResponse) => void;
    let sentSignal: AbortSignal | undefined;
    const fileForJob = vi.fn((_jobId: string, _reason: string, signal?: AbortSignal) => {
      sentSignal = signal;
      return new Promise<DisputeReadResponse>((resolve) => { finishFiling = resolve; });
    });
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [completed], next_cursor: null })
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    const disputesApi = disputesApiWith(vi.fn(), fileForJob);
    const view = render(<JobHistoryPage api={apiWith(listJobs)} disputesApi={disputesApi} user={CLIENT} />);
    const row = await screen.findByRole("listitem");
    fireEvent.click(within(row).getByRole("button", { name: "Mở tranh chấp" }));
    fireEvent.change(within(row).getByRole("textbox", { name: "Lý do tranh chấp" }), { target: { value: "Private reason" } });
    fireEvent.click(within(row).getByRole("button", { name: "Gửi tranh chấp" }));
    await waitFor(() => expect(fileForJob).toHaveBeenCalledTimes(1));

    view.rerender(<JobHistoryPage
      api={apiWith(listJobs)}
      disputesApi={disputesApi}
      user={{ ...CLIENT, id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: "client-two" }}
    />);
    expect(sentSignal?.aborted).toBe(true);
    await screen.findByText("Chưa có Job hoàn thành, thất bại hoặc đã hủy trong kết quả đã tải.");
    await act(async () => finishFiling(dispute(completed.id, { reason: "Private reason" })));
    expect(screen.queryByText("Private reason")).not.toBeInTheDocument();
    expect(screen.queryByText(/Hồ sơ tranh chấp đã lưu/)).not.toBeInTheDocument();
  });
});
