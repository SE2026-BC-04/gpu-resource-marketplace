import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AuthUser } from "../../api/auth";
import type { JobCollectionResponse, JobResponse, JobsApi } from "../../api/jobs";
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

describe("JobHistoryPage", () => {
  it("uses the server cursor and status filter, searches loaded IDs, and links to safe Job details", async () => {
    const failed = job("33333333-3333-4333-8333-333333333341", "FAILED");
    const listJobs = vi.fn<JobsApi["listJobs"]>()
      .mockResolvedValueOnce({ items: [failed, job("33333333-3333-4333-8333-333333333342", "RUNNING")], next_cursor: "cursor-2" })
      .mockResolvedValueOnce({ items: [job("33333333-3333-4333-8333-333333333343", "COMPLETED")], next_cursor: null })
      .mockResolvedValueOnce({ items: [failed], next_cursor: null });
    render(<JobHistoryPage api={apiWith(listJobs)} user={CLIENT} />);

    expect(await screen.findByRole("heading", { name: "Job History" })).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(1, { scope: "mine", limit: 20 }, expect.any(AbortSignal));
    expect(screen.getByText(failed.id)).toBeInTheDocument();
    expect(screen.queryByText("33333333-3333-4333-8333-333333333342")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View details for Job 33333333-3333-4333-8333-333333333341" })).toHaveAttribute("href", `#/jobs/${failed.id}`);

    fireEvent.change(screen.getByLabelText("Search loaded Job IDs"), { target: { value: "999" } });
    expect(screen.queryByText(failed.id)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search loaded Job IDs"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Load more history" }));
    expect(await screen.findByText("33333333-3333-4333-8333-333333333343")).toBeInTheDocument();
    expect(listJobs).toHaveBeenNthCalledWith(2, { scope: "mine", limit: 20, cursor: "cursor-2" }, expect.any(AbortSignal));

    fireEvent.change(screen.getByLabelText("Filter history by status"), { target: { value: "FAILED" } });
    await waitFor(() => expect(listJobs).toHaveBeenNthCalledWith(3, { scope: "mine", limit: 20, status: "FAILED" }, expect.any(AbortSignal)));
  });

  it("shows an explicit loaded-dataset search scope and an empty history state", async () => {
    render(<JobHistoryPage api={apiWith(vi.fn().mockResolvedValue({ items: [job("33333333-3333-4333-8333-333333333344", "QUEUED")], next_cursor: null } satisfies JobCollectionResponse))} user={CLIENT} />);
    expect(await screen.findByText("No completed, failed or cancelled Jobs are in the loaded results.")).toBeInTheDocument();
    expect(screen.getByText(/Search and the All history view apply to loaded results/i)).toBeInTheDocument();
  });

  it("keeps the current page while an old identity response resolves late", async () => {
    const pending: Array<(value: JobCollectionResponse) => void> = [];
    const listJobs = vi.fn<JobsApi["listJobs"]>(() => new Promise((resolve) => pending.push(resolve)));
    const view = render(<JobHistoryPage api={apiWith(listJobs)} user={CLIENT} />);
    const nextUser: AuthUser = { ...CLIENT, id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", loginName: "client-two" };
    view.rerender(<JobHistoryPage api={apiWith(listJobs)} user={nextUser} />);
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1]({ items: [job("33333333-3333-4333-8333-333333333345", "COMPLETED")], next_cursor: null }));
    expect(await screen.findByText("33333333-3333-4333-8333-333333333345")).toBeInTheDocument();
    await act(async () => pending[0]({ items: [job("33333333-3333-4333-8333-333333333346", "FAILED")], next_cursor: null }));
    expect(screen.queryByText("33333333-3333-4333-8333-333333333346")).not.toBeInTheDocument();
  });
});
