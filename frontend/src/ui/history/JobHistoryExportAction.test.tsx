import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AuthUser } from "../../api/auth";
import { createJobsApi } from "../../api/jobs";
import type { JobResponse, JobsApi } from "../../api/jobs";
import type { SessionStore } from "../../api/session";
import { downloadJobHistoryCsv } from "./jobHistoryExport";
import { JobHistoryExportAction } from "./JobHistoryExportAction";

vi.mock("../../api/jobs", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../api/jobs")>(),
  createJobsApi: vi.fn(),
}));
vi.mock("./jobHistoryExport", () => ({ downloadJobHistoryCsv: vi.fn() }));

const CLIENT: AuthUser = { id: "8bf66294-daf8-42fa-a167-50a3a43b7b66", loginName: "client-one", role: "CLIENT" };
const SESSION = {} as SessionStore;

function job(id: string, status: JobResponse["status"]): JobResponse {
  return {
    id,
    listing_id: "11111111-1111-4111-8111-111111111111",
    gpu_count: 2,
    duration_seconds: 60,
    status,
    failure_reason: status === "FAILED" ? "JOB_FAULT" : null,
    submitted_at: "2026-12-01T10:00:00.000000Z",
    started_at: "2026-12-01T10:01:00.000000Z",
    terminal_at: status === "QUEUED" || status === "RUNNING" ? null : "2026-12-01T10:03:00.000000Z",
  };
}

function apiWith(listJobs: JobsApi["listJobs"]): JobsApi {
  return { listJobs } as JobsApi;
}

const createJobsApiMock = vi.mocked(createJobsApi);
const downloadCsvMock = vi.mocked(downloadJobHistoryCsv);

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("Client Job history export action", () => {
  it("loads every role-scoped page before exporting only terminal Jobs", async () => {
    const first = job("33333333-3333-4333-8333-333333333351", "FAILED");
    const second = job("33333333-3333-4333-8333-333333333352", "COMPLETED");
    const active = job("33333333-3333-4333-8333-333333333353", "RUNNING");
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [first, active], next_cursor: "cursor-2" })
      .mockResolvedValueOnce({ items: [first, second], next_cursor: null });
    createJobsApiMock.mockReturnValue(apiWith(listJobs));
    render(<JobHistoryExportAction session={SESSION} user={CLIENT} />);

    fireEvent.click(screen.getByRole("button", { name: "Export Job History (CSV)" }));

    expect(await screen.findByText("Exported 2 terminal Jobs.")).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope: "mine", limit: 100 }, expect.any(AbortSignal));
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "mine", limit: 100, cursor: "cursor-2" }, expect.any(AbortSignal));
    expect(downloadCsvMock).toHaveBeenCalledOnce();
    expect(downloadCsvMock).toHaveBeenCalledWith([first, second]);
  });

  it("does not create a partial file when a later API page fails", async () => {
    const error = new Error("untrusted backend detail");
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [job("33333333-3333-4333-8333-333333333361", "FAILED")], next_cursor: "cursor-2" })
      .mockRejectedValueOnce(error);
    createJobsApiMock.mockReturnValue(apiWith(listJobs));
    render(<JobHistoryExportAction session={SESSION} user={CLIENT} />);

    fireEvent.click(screen.getByRole("button", { name: "Export Job History (CSV)" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Job history could not be exported. Please try again.");
    expect(screen.getByRole("alert")).not.toHaveTextContent("untrusted backend detail");
    expect(downloadCsvMock).not.toHaveBeenCalled();
  });

  it("does not download a header-only file when there are no terminal Jobs", async () => {
    const listJobs = vi.fn<JobsApi["listJobs"]>().mockResolvedValue({
      items: [job("33333333-3333-4333-8333-333333333362", "RUNNING")], next_cursor: null,
    });
    createJobsApiMock.mockReturnValue(apiWith(listJobs));
    render(<JobHistoryExportAction session={SESSION} user={CLIENT} />);

    fireEvent.click(screen.getByRole("button", { name: "Export Job History (CSV)" }));

    expect(await screen.findByText("No terminal Jobs to export.")).toBeInTheDocument();
    expect(downloadCsvMock).not.toHaveBeenCalled();
  });

  it("aborts the active API request when the Client cancels", async () => {
    let requestSignal: AbortSignal | undefined;
    const listJobs = vi.fn<JobsApi["listJobs"]>().mockImplementation((_query, signal) => new Promise((_resolve, reject) => {
      requestSignal = signal;
      signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    }));
    createJobsApiMock.mockReturnValue(apiWith(listJobs));
    render(<JobHistoryExportAction session={SESSION} user={CLIENT} />);

    fireEvent.click(screen.getByRole("button", { name: "Export Job History (CSV)" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel export" }));

    expect(requestSignal?.aborted).toBe(true);
    expect(await screen.findByText("Export canceled. No file was created.")).toBeInTheDocument();
    expect(downloadCsvMock).not.toHaveBeenCalled();
  });

  it("does not expose the Client export control to other roles", () => {
    render(<JobHistoryExportAction session={SESSION} user={{ ...CLIENT, role: "WORKER" }} />);
    expect(screen.queryByRole("button", { name: /Export Job History/i })).not.toBeInTheDocument();
    expect(createJobsApiMock).not.toHaveBeenCalled();
  });
});
