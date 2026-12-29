import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AuthUser, UserRole } from "../../api/auth";
import { JobsApiError } from "../../api/jobs";
import { ListingsApiError } from "../../api/listings";
import type { JobCollectionResponse, JobResponse, JobsApi } from "../../api/jobs";
import type { Listing, ListingPage, ListingsApi } from "../../api/listings";
import { config } from "../../config";
import { JobsPage, SubmitJobForm } from "./JobsPage";
import type { WalletPaymentProgress, WalletPaymentResult } from "../../api/walletPayment";
import { getLocalJobName } from "./localJobLabels";

const JOB_ID = "33333333-3333-4333-8333-333333333333";
const JOB_A = "33333333-3333-4333-8333-333333333331";
const JOB_B = "33333333-3333-4333-8333-333333333332";
const LISTING_ID = "22222222-2222-4222-8222-222222222222";
const WORKER_ID = "11111111-1111-4111-8111-111111111111";
const RESULT_ID = "44444444-4444-4444-8444-444444444444";
const ATTEMPT_ID = "55555555-5555-4555-8555-555555555555";
const KEY_ID = "66666666-6666-4666-8666-666666666666";

function job(status: JobResponse["status"] = "QUEUED", id = JOB_ID): JobResponse {
  return {
    id,
    listing_id: LISTING_ID,
    worker_id: WORKER_ID,
    gpu_count: 2,
    duration_seconds: 60,
    status,
    failure_reason: status === "FAILED" ? "WORKER_FAULT" : null,
    submitted_at: "2026-10-26T08:00:00.000000Z",
    started_at: null,
    terminal_at: status === "CANCELLED" ? "2026-10-26T08:01:00.000000Z" : null,
  };
}

function user(role: UserRole): AuthUser {
  return { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: `test_${role.toLowerCase()}`, role };
}

function listing(id = LISTING_ID, overrides: Partial<Listing> = {}): Listing {
  return {
    id,
    worker: {
      id: WORKER_ID,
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
    ...overrides,
  };
}

function listingsApi(list: ListingsApi["list"]): ListingsApi {
  return {
    list,
    get: vi.fn(),
    create: vi.fn(),
    patch: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
    readFundedPrice: vi.fn(),
    setFundedPrice: vi.fn(),
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function setup(role: UserRole = "CLIENT", overrides: Partial<JobsApi> = {}, listings?: ListingsApi, localJobNamesEnabled?: boolean, activeJobsOnly?: boolean) {
  const api: JobsApi = {
    listJobs: vi.fn().mockResolvedValue({ items: [job()], next_cursor: null } satisfies JobCollectionResponse),
    getJob: vi.fn().mockResolvedValue(job()),
    getSignedResult: vi.fn(),
    submitJob: vi.fn().mockResolvedValue(job()),
    cancelJob: vi.fn().mockResolvedValue(job("CANCELLED")),
    ...overrides,
  };
  render(<JobsPage api={api} user={user(role)} listingsApi={listings} localJobNamesEnabled={localJobNamesEnabled} activeJobsOnly={activeJobsOnly} />);
  return api;
}

async function findInDetail(text: string) {
  return within(await screen.findByRole("region", { name: "Chi tiết Job" })).findByText(text);
}

function confirmCancel() {
  const dialog = within(screen.getByRole("dialog", { name: "Hủy Job đang chờ?" }));
  fireEvent.click(dialog.getByRole("button", { name: "Xác nhận hủy" }));
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("GPU-005 Jobs frontend foundation", () => {
  it("loads active marketplace Listings and submits the selected Listing ID", async () => {
    const active = listing();
    const list = vi.fn().mockResolvedValue({ items: [active], next_cursor: null } satisfies ListingPage);
    const submitJob = vi.fn().mockResolvedValue(job("QUEUED"));
    const api = setup("CLIENT", { submitJob }, listingsApi(list));

    const listingSelect = await screen.findByRole("combobox", { name: "GPU / Listing đang cho thuê" });
    expect(list).toHaveBeenCalledWith(
      { scope: "marketplace", status: "ACTIVE", limit: 20, cursor: undefined },
      expect.any(AbortSignal),
    );
    expect(screen.getByText(/Số GPU còn trống là ảnh chụp/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /GPU Worker · NVIDIA A100 · 80 GB · 3 GPU trống/ })).toBeInTheDocument();

    fireEvent.change(listingSelect, { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));

    await waitFor(() => expect(submitJob).toHaveBeenCalledWith(expect.objectContaining({
      request: expect.objectContaining({ listing_id: LISTING_ID, gpu_count: 1, duration_seconds: 60 }),
    })));
    expect(await screen.findByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${JOB_ID}\\)`))).toBeInTheDocument();
    expect(api.submitJob).toHaveBeenCalledOnce();
  });

  it("stores a local Job name and displays it without adding it to the API request", async () => {
    const submitJob = vi.fn().mockResolvedValue(job("QUEUED"));
    setup("CLIENT", { submitJob }, undefined, true);

    fireEvent.change(screen.getByRole("textbox", { name: /Tên lượt thuê/ }), { target: { value: "  Thử mô hình A100  " } });
    fireEvent.change(screen.getByRole("textbox", { name: "Mã Listing (UUIDv4)" }), { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));

    await waitFor(() => expect(submitJob).toHaveBeenCalledOnce());
    expect(submitJob).toHaveBeenCalledWith({
      key: expect.any(String),
      request: { listing_id: LISTING_ID, gpu_count: 1, duration_seconds: 60 },
    });
    expect(getLocalJobName(JOB_ID)).toBe("Thử mô hình A100");
    await waitFor(() => expect(screen.getAllByText("Thử mô hình A100")).toHaveLength(2));
    expect(await findInDetail("Thử mô hình A100")).toBeInTheDocument();
  });

  it("keeps the GPU chosen in the marketplace and sends form submission through the wallet", async () => {
    const originalPaymentFlag = config.walletPaymentTestEnabled;
    config.walletPaymentTestEnabled = true;
    try {
      const payment = deferred<WalletPaymentResult>();
      const onSubmit = vi.fn();
      const onPaidSubmit = vi.fn((_attempt, report: WalletPaymentProgress) => {
        report("funding");
        return payment.promise;
      });
      const api = listingsApi(vi.fn().mockResolvedValue({ items: [], next_cursor: null }));
      api.get = vi.fn().mockResolvedValue(listing());
      render(
        <SubmitJobForm
          listingsApi={api}
          initialListingId={LISTING_ID}
          onSubmit={onSubmit}
          onPaidSubmit={onPaidSubmit}
          onSubmitted={vi.fn()}
          localJobNamesEnabled={false}
        />,
      );

      const action = screen.getByRole("button", { name: "Thanh toán FXTC và đặt thuê GPU" });
      await waitFor(() => expect(action).toBeEnabled());
      expect(screen.getByRole("combobox", { name: "GPU / Listing đang cho thuê" })).toHaveValue(LISTING_ID);
      expect(api.get).toHaveBeenCalledWith(LISTING_ID, expect.any(AbortSignal));

      fireEvent.submit((action as HTMLButtonElement).form!);
      expect(onSubmit).not.toHaveBeenCalled();
      expect(onPaidSubmit).toHaveBeenCalledWith(
        expect.objectContaining({ request: { listing_id: LISTING_ID, gpu_count: 1, duration_seconds: 60 } }),
        expect.any(Function),
      );
      expect(screen.getByText("Mở ví để xác nhận thanh toán FXTC.")).toBeInTheDocument();
      expect(screen.getByRole("spinbutton", { name: "Số lượng GPU" })).toBeDisabled();

      await act(async () => { payment.reject(new Error()); });
      expect(screen.getByRole("alert")).toHaveTextContent("Chưa xác định được kết quả thanh toán.");
      expect(screen.getByRole("button", { name: "Thanh toán FXTC và đặt thuê GPU" })).toBeDisabled();
    } finally {
      config.walletPaymentTestEnabled = originalPaymentFlag;
    }
  });


  it("allows queued submission on an ACTIVE Listing with no free GPUs", async () => {
    const fullyAllocated = listing(LISTING_ID, {
      allocated_gpu_count: 4,
      available_gpu_count: 0,
    });
    const list = vi.fn().mockResolvedValue({ items: [fullyAllocated], next_cursor: null } satisfies ListingPage);
    const submitJob = vi.fn().mockResolvedValue(job("QUEUED"));
    const api = setup("CLIENT", { submitJob }, listingsApi(list));

    const select = await screen.findByRole("combobox", { name: "GPU / Listing đang cho thuê" });
    expect(await screen.findByRole("option", {
      name: /GPU Worker · NVIDIA A100 · 80 GB · 0 GPU trống/,
    })).toBeInTheDocument();

    fireEvent.change(select, { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));

    await waitFor(() => expect(submitJob).toHaveBeenCalledWith(expect.objectContaining({
      request: expect.objectContaining({ listing_id: LISTING_ID, gpu_count: 1, duration_seconds: 60 }),
    })));
    expect(await screen.findByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${JOB_ID}\\)`))).toBeInTheDocument();
    expect(api.submitJob).toHaveBeenCalledOnce();
  });

  it("filters unavailable Listings and paginates with the opaque cursor unchanged", async () => {
    const secondId = "22222222-2222-4222-8222-222222222223";
    const cursor = "opaque/+cursor==";
    const list = vi.fn()
      .mockResolvedValueOnce({ items: [
        listing(LISTING_ID, {
          status: "PAUSED",
          accepting_jobs: false,
          worker: { ...listing().worker, display_name: "Paused Worker" },
        }),
        listing("22222222-2222-4222-8222-222222222224", {
          allocated_gpu_count: 4,
          available_gpu_count: 0,
          worker: { ...listing().worker, display_name: "Fully Allocated Worker" },
        }),
      ], next_cursor: cursor })
      .mockResolvedValueOnce({ items: [listing(secondId, { worker: { ...listing().worker, display_name: "Second Worker" } })], next_cursor: null });
    setup("CLIENT", {}, listingsApi(list));

    const select = await screen.findByRole("combobox", { name: "GPU / Listing đang cho thuê" });
    expect(screen.queryByRole("option", { name: /Paused Worker/ })).not.toBeInTheDocument();
    expect(await screen.findByRole("option", {
      name: /Fully Allocated Worker · NVIDIA A100 · 80 GB · 0 GPU trống/,
    })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tải thêm Listing" }));
    await screen.findByRole("option", { name: /Second Worker/ });
    expect(list).toHaveBeenNthCalledWith(2,
      { scope: "marketplace", status: "ACTIVE", limit: 20, cursor },
      expect.any(AbortSignal),
    );
    fireEvent.change(select, { target: { value: secondId } });
    expect(select).toHaveValue(secondId);
  });

  it("restarts Listing pagination from page one after an invalid cursor", async () => {
    const recoveredId = "22222222-2222-4222-8222-222222222223";
    const invalidatedCursor = "opaque/+cursor==";
    const firstPage = listing(LISTING_ID, {
      worker: { ...listing().worker, display_name: "Old first-page Worker" },
    });
    const recoveredFirstPage = listing(recoveredId, {
      worker: { ...listing().worker, display_name: "Recovered first-page Worker" },
    });
    const list = vi.fn()
      .mockResolvedValueOnce({ items: [firstPage], next_cursor: invalidatedCursor })
      .mockRejectedValueOnce(new ListingsApiError("INVALID_CURSOR", 400))
      .mockResolvedValueOnce({ items: [recoveredFirstPage], next_cursor: null });
    setup("CLIENT", {}, listingsApi(list));

    const select = await screen.findByRole("combobox", { name: "GPU / Listing đang cho thuê" });
    await screen.findByRole("option", { name: /Old first-page Worker/ });
    fireEvent.click(screen.getByRole("button", { name: "Tải thêm Listing" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Không tải được Listing.");
    fireEvent.click(screen.getByRole("button", { name: "Bắt đầu lại từ trang đầu" }));

    await screen.findByRole("option", { name: /Recovered first-page Worker/ });
    expect(list).toHaveBeenNthCalledWith(3,
      { scope: "marketplace", status: "ACTIVE", limit: 20, cursor: undefined },
      expect.any(AbortSignal),
    );
    expect(screen.queryByRole("option", { name: /Old first-page Worker/ })).not.toBeInTheDocument();
    expect(select).toHaveValue("");
  });

  it("reports Listing read failures safely, retries, and keeps empty submission disabled", async () => {
    const list = vi.fn()
      .mockRejectedValueOnce(new Error("provider secret must not reach the page"))
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    setup("CLIENT", {}, listingsApi(list));

    expect(await screen.findByRole("alert")).toHaveTextContent("Không tải được Listing.");
    expect(screen.queryByText(/provider secret/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Thử tải lại Listing" }));
    expect(await screen.findByText("Hiện chưa có GPU nào sẵn sàng cho thuê.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Đặt thuê GPU" })).toBeDisabled();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("shows loading then empty state and keeps retry available on list error", async () => {
    let resolve!: (value: JobCollectionResponse) => void;
    const listJobs = vi.fn(() => new Promise<JobCollectionResponse>((done) => { resolve = done; }));
    const api = setup("ADMIN", { listJobs });
    expect(screen.getByRole("status")).toHaveTextContent("Đang tải Job");
    resolve({ items: [], next_cursor: null });
    expect(await screen.findByText("Không có Job nào ở trang này.")).toBeInTheDocument();
    expect(api.listJobs).toHaveBeenCalledWith({ scope: "all", limit: 20, cursor: undefined }, expect.any(AbortSignal));

    cleanup();
    setup("ADMIN", { listJobs: vi.fn().mockRejectedValue(new JobsApiError("DEPENDENCY_UNAVAILABLE", 503)) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Dịch vụ tạm thời chưa sẵn sàng.");
    expect(screen.getByRole("button", { name: "Thử lại" })).toBeInTheDocument();
  });

  it.each(["constructor", "toString", "__proto__", "UNRECOGNIZED_ERROR"])(
    "shows only a safe fallback for error code %s",
    async (code) => {
      setup("ADMIN", { listJobs: vi.fn().mockRejectedValue(new JobsApiError(code, 400)) });
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("Không thể xử lý yêu cầu lúc này.");
      expect(alert.textContent).not.toMatch(/function Object|function toString|\[object Object\]/);
    },
  );

  it.each([
    ["CLIENT", "Thuê GPU", "mine"],
    ["WORKER", "Job được giao", "assigned"],
    ["ADMIN", "Tất cả Job", "all"],
  ] as const)("uses role-scoped list reads for %s", async (role, title, scope) => {
    const api = setup(role);
    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    await waitFor(() => expect(api.listJobs).toHaveBeenCalledWith({ scope, limit: 20, cursor: undefined }, expect.any(AbortSignal)));
    expect(screen.getByText(JOB_ID)).toBeInTheDocument();
    expect(screen.queryByText(WORKER_ID)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("client_id");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("does not render a previous identity's list while the next role-scoped request is pending", async () => {
    let finishWorkerList!: (value: JobCollectionResponse) => void;
    const api: JobsApi = {
      listJobs: vi.fn()
        .mockResolvedValueOnce({ items: [job()], next_cursor: null })
        .mockImplementationOnce(() => new Promise((resolve) => { finishWorkerList = resolve; })),
      getJob: vi.fn().mockResolvedValue(job()),
      getSignedResult: vi.fn(),
      submitJob: vi.fn().mockResolvedValue(job()),
      cancelJob: vi.fn().mockResolvedValue(job("CANCELLED")),
    };
    const view = render(<JobsPage api={api} user={user("CLIENT")} />);
    expect(await screen.findByText(JOB_ID)).toBeInTheDocument();
    view.rerender(<JobsPage api={api} user={{ ...user("WORKER"), id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" }} />);
    expect(screen.getByRole("heading", { name: "Job được giao" })).toBeInTheDocument();
    expect(screen.queryByText(JOB_ID)).not.toBeInTheDocument();
    expect(screen.getByText("Đang tải Job…")).toBeInTheDocument();
    finishWorkerList({ items: [], next_cursor: null });
  });

  it("keeps pagination cursor opaque and resets it when filters change", async () => {
    const listJobs = vi.fn()
      .mockResolvedValueOnce({ items: [job()], next_cursor: "opaque-cursor-2" })
      .mockResolvedValueOnce({ items: [], next_cursor: null })
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    const api = setup("CLIENT", { listJobs });
    await screen.findByText(JOB_ID);
    fireEvent.click(screen.getByRole("button", { name: "Trang sau" }));
    await waitFor(() => expect(api.listJobs).toHaveBeenNthCalledWith(2,
      { scope: "mine", limit: 20, cursor: "opaque-cursor-2" }, expect.any(AbortSignal)));
    fireEvent.change(screen.getByLabelText("Lọc theo trạng thái"), { target: { value: "COMPLETED" } });
    await waitFor(() => expect(api.listJobs).toHaveBeenNthCalledWith(3,
      { scope: "mine", limit: 20, cursor: undefined, status: "COMPLETED" }, expect.any(AbortSignal)));
  });

  it("recovers an invalid server cursor by restarting pagination from page one", async () => {
    const listJobs = vi.fn()
      .mockResolvedValueOnce({ items: [job()], next_cursor: "cursor-page-2" })
      .mockRejectedValueOnce(new JobsApiError("INVALID_CURSOR", 400))
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    const api = setup("CLIENT", { listJobs });
    await screen.findByText(JOB_ID);
    fireEvent.click(screen.getByRole("button", { name: "Trang sau" }));
    await screen.findByRole("button", { name: "Bắt đầu lại từ trang đầu" });
    fireEvent.click(screen.getByRole("button", { name: "Bắt đầu lại từ trang đầu" }));
    await waitFor(() => expect(api.listJobs).toHaveBeenNthCalledWith(3,
      { scope: "mine", limit: 20, cursor: undefined }, expect.any(AbortSignal)));
  });

  it("uses only active rental queries in the local Client list and links to history", async () => {
    const queued = job("QUEUED", JOB_A);
    const running = job("RUNNING", JOB_A);
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [queued, job("QUEUED", JOB_B)], next_cursor: "queued-next" })
      .mockResolvedValueOnce({ items: [running], next_cursor: null })
      .mockResolvedValueOnce({ items: [job("QUEUED", JOB_B)], next_cursor: "queued-next" })
      .mockResolvedValueOnce({ items: [], next_cursor: null });
    setup("CLIENT", { listJobs }, undefined, undefined, true);

    const rentals = within(screen.getByRole("region", { name: "Lượt thuê đang hoạt động" }));
    await rentals.findByText(JOB_A);
    expect(rentals.getAllByText(JOB_A)).toHaveLength(1);
    expect(rentals.getByRole("button", { name: new RegExp(JOB_A) })).toHaveTextContent("Đang chạy");
    expect(rentals.queryByRole("option", { name: "Hoàn thành" })).not.toBeInTheDocument();
    expect(rentals.getByRole("link", { name: "Xem lịch sử lượt thuê" })).toHaveAttribute("href", "#/history");
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope: "mine", limit: 20, status: "QUEUED" }, expect.any(AbortSignal));
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "mine", limit: 20, status: "RUNNING" }, expect.any(AbortSignal));

    fireEvent.change(rentals.getByLabelText("Lọc theo trạng thái"), { target: { value: "QUEUED" } });
    fireEvent.click(await rentals.findByRole("button", { name: "Trang sau" }));
    await waitFor(() => expect(listJobs).toHaveBeenNthCalledWith(4,
      { scope: "mine", limit: 20, status: "QUEUED", cursor: "queued-next" }, expect.any(AbortSignal)));
  });

  it.each([
    ["WORKER", "assigned"],
    ["ADMIN", "all"],
  ] as const)("requests live %s lists using the existing role scope", async (role, scope) => {
    const listJobs = vi.fn<JobsApi["listJobs"]>().mockResolvedValue({ items: [], next_cursor: null });
    setup(role, { listJobs }, undefined, undefined, true);
    expect(await screen.findByText("Không có Job đang hoạt động.")).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope, limit: 20, status: "QUEUED" }, expect.any(AbortSignal));
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope, limit: 20, status: "RUNNING" }, expect.any(AbortSignal));
    expect(screen.queryByRole("option", { name: "Thất bại" })).not.toBeInTheDocument();
  });
  it("can still open a completed rental deep link with an empty active list", async () => {
    const listJobs = vi.fn().mockResolvedValue({ items: [], next_cursor: null });
    const completed = { ...job("COMPLETED"), terminal_at: "2026-10-26T08:01:00.000000Z" };
    const api: JobsApi = {
      listJobs, getJob: vi.fn().mockResolvedValue(completed), getSignedResult: vi.fn().mockResolvedValue(null),
      submitJob: vi.fn(), cancelJob: vi.fn(),
    };
    render(<JobsPage api={api} user={user("CLIENT")} selectedJobId={JOB_ID} activeJobsOnly />);

    expect(await screen.findByText("Không có lượt thuê đang hoạt động.")).toBeInTheDocument();
    const detail = within(await screen.findByRole("region", { name: "Chi tiết Job" }));
    expect(detail.getByText("Hoàn thành")).toBeInTheDocument();
    expect(api.getJob).toHaveBeenCalledWith(JOB_ID, expect.any(AbortSignal));
  });
  it("loads a safe detail projection and shows Cancel only for a Client's QUEUED Job", async () => {
    setup("CLIENT");
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await screen.findByRole("region", { name: "Chi tiết Job" })).toBeInTheDocument();
    expect(screen.getByText(WORKER_ID)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hủy Job" })).toBeInTheDocument();

    cleanup();
    setup("WORKER", { getJob: vi.fn().mockResolvedValue(job("RUNNING")) });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Đang chạy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
    expect(screen.queryByText(WORKER_ID)).not.toBeInTheDocument();

    cleanup();
    setup("CLIENT", { getJob: vi.fn().mockResolvedValue(job("RUNNING")) });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Đang chạy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });

  it("counts down a local rental and waits for the terminal Job before saying the GPU was released", async () => {
    const originalDemoFlag = config.localDemoAccountsEnabled;
    config.localDemoAccountsEnabled = true;
    vi.useFakeTimers();
    const start = new Date("2026-10-26T08:00:00.000Z");
    vi.setSystemTime(start);
    const queued = { ...job("QUEUED"), duration_seconds: 2 };
    const running = { ...queued, status: "RUNNING" as const, started_at: start.toISOString() };
    let current: JobResponse = queued;
    try {
      setup("ADMIN", { listJobs: vi.fn().mockResolvedValue({ items: [queued], next_cursor: null }), getJob: vi.fn(async () => current) });
      await act(async () => {});
      fireEvent.click(screen.getByRole("button", { name: /Thuê 2 GPU/ }));
      await act(async () => {});
      expect(screen.getByText("Đồng hồ bắt đầu khi GPU được phân bổ.")).toBeInTheDocument();

      current = { ...running, started_at: new Date(start.getTime() + 2000).toISOString() };
      await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
      const timer = screen.getByRole("timer", { name: "Thời gian giữ GPU còn lại" });
      expect(timer).toHaveTextContent("00:00:02");

      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(timer).toHaveTextContent("00:00:01");
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(timer).toHaveTextContent("00:00:00");
      expect(screen.getByText(/Đang chờ hệ thống xác nhận trả GPU/)).toBeInTheDocument();
      expect(screen.queryByText("Đã trả GPU.")).not.toBeInTheDocument();

      current = { ...current, status: "COMPLETED", terminal_at: new Date(start.getTime() + 6000).toISOString() };
      await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
      expect(screen.getByText("Đã trả GPU.")).toBeInTheDocument();
      expect(screen.queryByRole("timer")).not.toBeInTheDocument();
    } finally {
      cleanup();
      vi.useRealTimers();
      config.localDemoAccountsEnabled = originalDemoFlag;
    }
  });

  it("shows the public Worker name for an Admin Job without expanding its ID projection", async () => {
    const listings = listingsApi(vi.fn());
    listings.get = vi.fn().mockResolvedValue(listing());
    const completed = { ...job("COMPLETED"), worker_id: undefined, started_at: "2026-10-26T08:00:01.000000Z" };
    setup("ADMIN", { getJob: vi.fn().mockResolvedValue(completed) }, listings);

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("GPU Worker")).toBeInTheDocument();
    expect(await findInDetail("Worker thực hiện")).toBeInTheDocument();
    expect(listings.get).toHaveBeenCalledWith(LISTING_ID, expect.any(AbortSignal));
    expect(screen.queryByText(WORKER_ID)).not.toBeInTheDocument();
  });

  it("does not show a Worker name when the Listing does not match the Job Worker", async () => {
    const active = listing();
    const listings = listingsApi(vi.fn().mockResolvedValue({ items: [active], next_cursor: null }));
    listings.get = vi.fn().mockResolvedValue({
      ...active,
      worker: { ...active.worker, id: JOB_A, display_name: "Worker không khớp" },
    });
    setup("CLIENT", {}, listings);

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Nhà cung cấp GPU")).toBeInTheDocument();
    expect(await findInDetail("Chưa xác minh được tên Worker")).toBeInTheDocument();
    expect(screen.queryByText("Worker không khớp")).not.toBeInTheDocument();
    expect(screen.getByText(WORKER_ID)).toBeInTheDocument();
  });

  it("lets a Client load and inspect the accepted Signed Result for a terminal Job", async () => {
    const receipt = {
      verified: true,
      accepted_at: "2026-10-26T08:02:00.123456Z",
      payload: {
        schema_version: "1",
        result_id: RESULT_ID,
        job_id: JOB_ID,
        attempt_id: ATTEMPT_ID,
        worker_id: WORKER_ID,
        listing_id: LISTING_ID,
        outcome: "SUCCESS",
        failure_reason: null,
        result_digest: `sha256:${"a".repeat(64)}`,
        finished_at: "2026-10-26T08:01:00.123456Z",
        key_id: KEY_ID,
      },
      signature: "A".repeat(86),
      signature_encoding: "base64url-no-padding",
    };
    const getSignedResult = vi.fn().mockResolvedValue(receipt);
    setup("CLIENT", {
      getJob: vi.fn().mockResolvedValue(job("COMPLETED")),
      getSignedResult,
    });

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Hoàn thành")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Xem kết quả đã ký" }));

    expect(await screen.findByText(RESULT_ID)).toBeInTheDocument();
    expect(screen.getByText(ATTEMPT_ID)).toBeInTheDocument();
    expect(screen.getByText("Manager đã chấp nhận biên nhận này; đây không phải sự thật gốc của mô phỏng.")).toBeInTheDocument();
    expect(screen.getByText("SUCCESS")).toBeInTheDocument();
    expect(screen.getByText(`sha256:${"a".repeat(64)}`)).toBeInTheDocument();
    expect(screen.getByText("A".repeat(86))).toBeInTheDocument();
    expect(getSignedResult).toHaveBeenCalledOnce();
    expect(getSignedResult).toHaveBeenCalledWith(JOB_ID, expect.any(AbortSignal));
  });

  it("does not offer signed-result reads for nonterminal or non-Client Jobs", async () => {
    const getSignedResult = vi.fn();
    setup("CLIENT", {
      getJob: vi.fn().mockResolvedValue(job("RUNNING")),
      getSignedResult,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Đang chạy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem kết quả đã ký" })).not.toBeInTheDocument();

    cleanup();
    setup("WORKER", {
      getJob: vi.fn().mockResolvedValue(job("COMPLETED")),
      getSignedResult,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Hoàn thành")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem kết quả đã ký" })).not.toBeInTheDocument();
    expect(getSignedResult).not.toHaveBeenCalled();

    cleanup();
    setup("CLIENT", {
      getJob: vi.fn().mockResolvedValue({ ...job("FAILED"), failure_reason: "SYSTEM_FAULT" }),
      getSignedResult,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Lỗi hệ thống")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem kết quả đã ký" })).not.toBeInTheDocument();
    expect(getSignedResult).not.toHaveBeenCalled();
  });

  it("does not offer a signed-result read for a FAILED Job without a definitive failure reason", async () => {
    const getSignedResult = vi.fn();
    setup("CLIENT", {
      getJob: vi.fn().mockResolvedValue({ ...job("FAILED"), failure_reason: null }),
      getSignedResult,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Thất bại")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xem kết quả đã ký" })).not.toBeInTheDocument();
    expect(getSignedResult).not.toHaveBeenCalled();
  });

  it("shows an explicit no-accepted-receipt state for a terminal Job without V1 evidence", async () => {
    const getSignedResult = vi.fn().mockRejectedValue(new JobsApiError("SIGNED_RESULT_NOT_FOUND", 404));
    setup("CLIENT", {
      getJob: vi.fn().mockResolvedValue(job("FAILED")),
      getSignedResult,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    expect(await findInDetail("Thất bại")).toBeInTheDocument();
    expect(getSignedResult).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Xem kết quả đã ký" }));
    expect(await screen.findByText("Chưa có kết quả đã ký được chấp nhận cho Job này.")).toBeInTheDocument();
    expect(screen.queryByText("API xác nhận biên nhận Signed Result V1 này đã được chấp nhận.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Tải lại kết quả đã ký" })).toBeInTheDocument();
    expect(getSignedResult).toHaveBeenCalledOnce();
  });

  it("P2-02C preserves successful cancellation behavior and refreshes the list", async () => {
    const listJobs = vi.fn().mockResolvedValue({ items: [job()], next_cursor: null });
    const api = setup("CLIENT", { listJobs });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(api.cancelJob).toHaveBeenCalledWith(JOB_ID));
    expect(await findInDetail("Đã hủy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2));
    expect(api.cancelJob).toHaveBeenCalledTimes(1);
  });

  it("keeps a QUEUED Job untouched when the Client backs out of the cancel dialog", async () => {
    const api = setup("CLIENT");
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_ID) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    fireEvent.click(screen.getByRole("button", { name: "Quay lại" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Hủy Job" }));
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.cancelJob).not.toHaveBeenCalled();
    expect(await findInDetail("Đang chờ")).toBeInTheDocument();
  });

  it("P2-01A selects and shows the submitted Job instead of leaving the previous selection", async () => {
    const api = setup("CLIENT", {
      listJobs: vi.fn()
        .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A)], next_cursor: null })
        .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null }),
      getJob: vi.fn().mockImplementation((id: string) => Promise.resolve(job("QUEUED", id))),
      submitJob: vi.fn().mockResolvedValue(job("QUEUED", JOB_B)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    const detailRegion = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailRegion).findByText(JOB_A)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Mã Listing (UUIDv4)"), { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));

    const selectedB = await screen.findByRole("button", { name: new RegExp(JOB_B) });
    await waitFor(() => expect(selectedB).toHaveAttribute("aria-current", "true"));
    expect(screen.getByRole("button", { name: new RegExp(JOB_A) })).not.toHaveAttribute("aria-current", "true");
    await waitFor(() => expect(screen.getByRole("region", { name: "Chi tiết Job" })).toHaveTextContent(JOB_B));
    expect(api.listJobs).toHaveBeenCalledTimes(2);
  });

  it("P2-01B ignores a stale detail response that completes after a successful new submission", async () => {
    const detailA = deferred<JobResponse>();
    const api = setup("CLIENT", {
      listJobs: vi.fn()
        .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A)], next_cursor: null })
        .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null }),
      getJob: vi.fn().mockImplementation((id: string) => id === JOB_A
        ? detailA.promise
        : Promise.resolve(job("QUEUED", JOB_B))),
      submitJob: vi.fn().mockResolvedValue(job("QUEUED", JOB_B)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    await waitFor(() => expect(api.getJob).toHaveBeenCalledWith(JOB_A, expect.any(AbortSignal)));
    fireEvent.change(screen.getByLabelText("Mã Listing (UUIDv4)"), { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));
    expect(await within(await screen.findByRole("region", { name: "Chi tiết Job" })).findByText(JOB_B)).toBeInTheDocument();

    await act(async () => {
      detailA.resolve(job("QUEUED", JOB_A));
      await detailA.promise;
    });

    const currentDetail = within(screen.getByRole("region", { name: "Chi tiết Job" }));
    expect(currentDetail.getByText(JOB_B)).toBeInTheDocument();
    expect(currentDetail.queryByText(JOB_A)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: new RegExp(JOB_B) })).toHaveAttribute("aria-current", "true");
    expect(screen.queryByText("Đang tải chi tiết Job…")).not.toBeInTheDocument();
  });

  it("P2-01C keeps the same Job selected after cancel and refreshes its list state", async () => {
    const listJobs = vi.fn()
      .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A)], next_cursor: null })
      .mockResolvedValueOnce({ items: [job("CANCELLED", JOB_A)], next_cursor: null });
    const api = setup("CLIENT", {
      listJobs,
      getJob: vi.fn().mockResolvedValue(job("QUEUED", JOB_A)),
      cancelJob: vi.fn().mockResolvedValue(job("CANCELLED", JOB_A)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(api.cancelJob).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: new RegExp(JOB_A) })).toHaveAttribute("aria-current", "true");
    expect(await within(screen.getByRole("region", { name: "Chi tiết Job" })).findByText("Đã hủy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });

  it("P2-02A reconciles a Cancel 409 against the server and removes the stale Cancel action", async () => {
    const listJobs = vi.fn()
      .mockResolvedValueOnce({ items: [job("QUEUED", JOB_A)], next_cursor: null })
      .mockResolvedValueOnce({ items: [job("RUNNING", JOB_A)], next_cursor: null });
    const getJob = vi.fn()
      .mockResolvedValueOnce(job("QUEUED", JOB_A))
      .mockResolvedValueOnce(job("RUNNING", JOB_A));
    const cancelJob = vi.fn().mockRejectedValue(new JobsApiError("JOB_NOT_CANCELLABLE", 409));
    setup("CLIENT", { listJobs, getJob, cancelJob });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();

    expect(await within(screen.getByRole("region", { name: "Chi tiết Job" })).findByText("Đang chạy")).toBeInTheDocument();
    expect(getJob).toHaveBeenCalledTimes(2);
    // Detail reconciliation can render before the list refresh effect runs.
    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2));
    expect(cancelJob).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });

  it("P2-02B locks Cancel when conflict reconciliation fails and allows an explicit status reload", async () => {
    const getJob = vi.fn()
      .mockResolvedValueOnce(job("QUEUED", JOB_A))
      .mockRejectedValueOnce(new JobsApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockResolvedValueOnce(job("RUNNING", JOB_A));
    const api = setup("CLIENT", {
      listJobs: vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A)], next_cursor: null }),
      getJob,
      cancelJob: vi.fn().mockRejectedValue(new JobsApiError("JOB_NOT_CANCELLABLE", 409)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    expect(await screen.findByRole("alert")).toHaveTextContent("Dịch vụ tạm thời chưa sẵn sàng.");
    expect(screen.getByRole("button", { name: "Tải lại trạng thái" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hủy Job" })).toBeDisabled();
    expect(within(screen.getByRole("region", { name: "Chi tiết Job" })).queryByText("Đã hủy")).not.toBeInTheDocument();
    expect(api.cancelJob).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Tải lại trạng thái" }));
    expect(await within(screen.getByRole("region", { name: "Chi tiết Job" })).findByText("Đang chạy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });

  it("P2-02D reconciles an uncertain Cancel without automatically posting Cancel again", async () => {
    const getJob = vi.fn()
      .mockResolvedValueOnce(job("QUEUED", JOB_A))
      .mockResolvedValueOnce(job("RUNNING", JOB_A));
    const cancelJob = vi.fn().mockRejectedValue(new JobsApiError("NETWORK_ERROR", 0));
    const api = setup("CLIENT", {
      listJobs: vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A)], next_cursor: null }),
      getJob,
      cancelJob,
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    expect(await within(screen.getByRole("region", { name: "Chi tiết Job" })).findByText("Đang chạy")).toBeInTheDocument();
    expect(api.getJob).toHaveBeenCalledTimes(2);
    expect(cancelJob).toHaveBeenCalledTimes(1);
    expect(within(screen.getByRole("region", { name: "Chi tiết Job" })).queryByText("Đã hủy")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });

  it("P2-03A ignores a late successful Cancel for A after selecting B", async () => {
    const cancelA = deferred<JobResponse>();
    const listJobs = vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null });
    const api = setup("CLIENT", {
      listJobs,
      getJob: vi.fn().mockImplementation((id: string) => Promise.resolve(job("QUEUED", id))),
      cancelJob: vi.fn().mockReturnValue(cancelA.promise),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    const detailRegion = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailRegion).findByText(JOB_A)).toBeInTheDocument();
    fireEvent.click(within(detailRegion).getByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(api.cancelJob).toHaveBeenCalledWith(JOB_A));

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_B) }));
    const selectedB = screen.getByRole("button", { name: new RegExp(JOB_B) });
    await waitFor(() => expect(selectedB).toHaveAttribute("aria-current", "true"));
    const detailB = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailB).findByText(JOB_B)).toBeInTheDocument();
    cancelA.resolve(job("CANCELLED", JOB_A));

    await waitFor(() => expect(listJobs).toHaveBeenCalledTimes(2));
    expect(within(screen.getByRole("region", { name: "Chi tiết Job" })).getByText(JOB_B)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: new RegExp(JOB_B) })).toHaveAttribute("aria-current", "true");
    expect(within(screen.getByRole("region", { name: "Chi tiết Job" })).getByRole("button", { name: "Hủy Job" })).toBeEnabled();
    expect(api.cancelJob).toHaveBeenCalledTimes(1);
  });

  it("P2-03B ignores a late 409 reconciliation for A after selecting B", async () => {
    const reconciliationA = deferred<JobResponse>();
    const getJob = vi.fn()
      .mockResolvedValueOnce(job("QUEUED", JOB_A))
      .mockReturnValueOnce(reconciliationA.promise)
      .mockImplementation((id: string) => Promise.resolve(job("QUEUED", id)));
    const api = setup("CLIENT", {
      listJobs: vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null }),
      getJob,
      cancelJob: vi.fn().mockRejectedValue(new JobsApiError("JOB_NOT_CANCELLABLE", 409)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(getJob).toHaveBeenCalledTimes(2));

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_B) }));
    const selectedB = screen.getByRole("button", { name: new RegExp(JOB_B) });
    await waitFor(() => expect(selectedB).toHaveAttribute("aria-current", "true"));
    const detailB = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailB).findByText(JOB_B)).toBeInTheDocument();
    await act(async () => {
      reconciliationA.resolve(job("RUNNING", JOB_A));
      await reconciliationA.promise;
    });

    const currentDetailB = within(screen.getByRole("region", { name: "Chi tiết Job" }));
    expect(currentDetailB.getByText(JOB_B)).toBeInTheDocument();
    expect(currentDetailB.queryByText(JOB_A)).not.toBeInTheDocument();
    expect(currentDetailB.getByRole("button", { name: "Hủy Job" })).toBeEnabled();
    expect(currentDetailB.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: new RegExp(JOB_B) })).toHaveAttribute("aria-current", "true");
    expect(api.cancelJob).toHaveBeenCalledTimes(1);
  });

  it("P2-03C keeps A's failed reconciliation state isolated after selecting B", async () => {
    const reconciliationA = deferred<JobResponse>();
    const getJob = vi.fn()
      .mockResolvedValueOnce(job("QUEUED", JOB_A))
      .mockReturnValueOnce(reconciliationA.promise)
      .mockImplementation((id: string) => Promise.resolve(job("QUEUED", id)));
    const api = setup("CLIENT", {
      listJobs: vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null }),
      getJob,
      cancelJob: vi.fn().mockRejectedValue(new JobsApiError("NETWORK_ERROR", 0)),
    });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    fireEvent.click(await screen.findByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(getJob).toHaveBeenCalledTimes(2));

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_B) }));
    const selectedB = screen.getByRole("button", { name: new RegExp(JOB_B) });
    await waitFor(() => expect(selectedB).toHaveAttribute("aria-current", "true"));
    const detailB = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailB).findByText(JOB_B)).toBeInTheDocument();
    await act(async () => {
      reconciliationA.reject(new JobsApiError("DEPENDENCY_UNAVAILABLE", 503));
      await reconciliationA.promise.catch(() => undefined);
    });

    const currentDetailB = within(screen.getByRole("region", { name: "Chi tiết Job" }));
    expect(currentDetailB.getByText(JOB_B)).toBeInTheDocument();
    expect(currentDetailB.queryByText(JOB_A)).not.toBeInTheDocument();
    expect(currentDetailB.queryByRole("alert")).not.toBeInTheDocument();
    expect(currentDetailB.getByRole("button", { name: "Hủy Job" })).toBeEnabled();
    expect(screen.getByRole("button", { name: new RegExp(JOB_B) })).toHaveAttribute("aria-current", "true");
    expect(api.cancelJob).toHaveBeenCalledTimes(1);
  });

  it("P2-03D starts a fresh A detail request after A to B to A and ignores old reconciliation", async () => {
    const reconciliationA = deferred<JobResponse>();
    const currentDetailA = deferred<JobResponse>();
    let aReads = 0;
    const getJob = vi.fn((id: string) => {
      if (id === JOB_A) {
        aReads += 1;
        if (aReads === 1) return Promise.resolve(job("QUEUED", JOB_A));
        if (aReads === 2) return reconciliationA.promise;
        return currentDetailA.promise;
      }
      return Promise.resolve(job("QUEUED", JOB_B));
    });
    const api = setup("CLIENT", {
      listJobs: vi.fn().mockResolvedValue({ items: [job("QUEUED", JOB_A), job("QUEUED", JOB_B)], next_cursor: null }),
      getJob,
      cancelJob: vi.fn().mockRejectedValue(new JobsApiError("JOB_NOT_CANCELLABLE", 409)),
    });

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_A) }));
    const initialDetailA = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(initialDetailA).findByText(JOB_A)).toBeInTheDocument();
    fireEvent.click(within(initialDetailA).getByRole("button", { name: "Hủy Job" }));
    confirmCancel();
    await waitFor(() => expect(getJob).toHaveBeenCalledTimes(2));
    expect(getJob).toHaveBeenLastCalledWith(JOB_A);

    fireEvent.click(await screen.findByRole("button", { name: new RegExp(JOB_B) }));
    const detailB = await screen.findByRole("region", { name: "Chi tiết Job" });
    expect(await within(detailB).findByText(JOB_B)).toBeInTheDocument();
    expect(within(detailB).getByRole("button", { name: "Hủy Job" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: new RegExp(JOB_A) }));
    await waitFor(() => expect(getJob).toHaveBeenCalledTimes(4));
    expect(screen.getByText("Đang tải chi tiết Job…")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Chi tiết Job" })).not.toBeInTheDocument();

    await act(async () => {
      currentDetailA.resolve(job("RUNNING", JOB_A));
      await currentDetailA.promise;
    });
    const freshDetailA = within(screen.getByRole("region", { name: "Chi tiết Job" }));
    expect(freshDetailA.getByText(JOB_A)).toBeInTheDocument();
    expect(freshDetailA.getByRole("status")).toHaveTextContent("Đang chạy");
    expect(freshDetailA.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();

    await act(async () => {
      reconciliationA.resolve(job("QUEUED", JOB_A));
      await reconciliationA.promise;
    });
    expect(freshDetailA.getByText(JOB_A)).toBeInTheDocument();
    expect(freshDetailA.getByRole("status")).toHaveTextContent("Đang chạy");
    expect(freshDetailA.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
    expect(api.cancelJob).toHaveBeenCalledTimes(1);
    expect(getJob).toHaveBeenCalledTimes(4);
  });

  it("prevents a double submit and retains the same key and payload after an uncertain response", async () => {
    const resolveRetry = (() => {
      let finish!: (value: JobResponse) => void;
      const pending = new Promise<JobResponse>((resolve) => { finish = resolve; });
      return { pending, finish: () => finish(job()) };
    })();
    const submitJob = vi.fn()
      .mockRejectedValueOnce(new JobsApiError("NETWORK_ERROR", 0))
      .mockReturnValueOnce(resolveRetry.pending);
    setup("CLIENT", { submitJob });

    fireEvent.change(screen.getByLabelText("Mã Listing (UUIDv4)"), { target: { value: LISTING_ID } });
    fireEvent.change(screen.getByLabelText("Số lượng GPU"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Thời lượng (giây)"), { target: { value: "60" } });
    const submit = screen.getByRole("button", { name: "Đặt thuê GPU" });
    fireEvent.click(submit);
    fireEvent.click(submit);
    await screen.findByRole("button", { name: "Thử lại yêu cầu thuê" });
    expect(submitJob).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Số lượng GPU")).toBeDisabled();

    const firstAttempt = submitJob.mock.calls[0][0];
    fireEvent.click(screen.getByRole("button", { name: "Thử lại yêu cầu thuê" }));
    await waitFor(() => expect(submitJob).toHaveBeenCalledTimes(2));
    expect(submitJob.mock.calls[1][0]).toBe(firstAttempt);
    expect(submitJob.mock.calls[1][0].key).toBe(firstAttempt.key);
    expect(submitJob.mock.calls[1][0].request).toEqual({ listing_id: LISTING_ID, gpu_count: 2, duration_seconds: 60 });
    resolveRetry.finish();
    expect(await screen.findByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${JOB_ID}\\)`))).toBeInTheDocument();
  });

  it("reuses the key for the same rejected logical submission and creates a new one only after input changes", async () => {
    const submitJob = vi.fn()
      .mockRejectedValueOnce(new JobsApiError("IDEMPOTENCY_KEY_REUSED", 409))
      .mockRejectedValueOnce(new JobsApiError("IDEMPOTENCY_KEY_REUSED", 409))
      .mockResolvedValueOnce(job());
    setup("CLIENT", { submitJob });
    fireEvent.change(screen.getByLabelText("Mã Listing (UUIDv4)"), { target: { value: LISTING_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));
    await screen.findByText("Khóa yêu cầu này đã được dùng với nội dung khác.");
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));
    await waitFor(() => expect(submitJob).toHaveBeenCalledTimes(2));
    expect(submitJob.mock.calls[1][0].key).toBe(submitJob.mock.calls[0][0].key);

    fireEvent.change(screen.getByLabelText("Số lượng GPU"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt thuê GPU" }));
    await screen.findByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${JOB_ID}\\)`));
    expect(submitJob).toHaveBeenCalledTimes(3);
    expect(submitJob.mock.calls[2][0].key).not.toBe(submitJob.mock.calls[0][0].key);
    expect(submitJob.mock.calls[2][0].request.gpu_count).toBe(2);
  });

  it("does not expose Submit to Worker/Admin or protected Job fields", async () => {
    const unsafe = { ...job(), client_id: "private-client-id", simulation_reference: { expected_digest: "secret" } };
    setup("ADMIN", { listJobs: vi.fn().mockResolvedValue({ items: [unsafe], next_cursor: null }) });
    expect(await screen.findByText(JOB_ID)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Đặt thuê GPU" })).not.toBeInTheDocument();
    expect(screen.queryByText("private-client-id")).not.toBeInTheDocument();
    expect(screen.queryByText("secret")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hủy Job" })).not.toBeInTheDocument();
  });
});
