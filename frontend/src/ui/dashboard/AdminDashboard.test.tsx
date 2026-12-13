import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdminDashboard } from "./AdminDashboard";
import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";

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

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AdminDashboard", () => {
  it("shows exactly the server-provided nine counts and labels retained Job counts", async () => {
    const api: AdminDashboardApi = { read: vi.fn().mockResolvedValue(counts) };
    render(<AdminDashboard api={api} />);

    expect(await screen.findByRole("heading", { name: "Admin Dashboard" })).toBeInTheDocument();
    expect(screen.getByText("12,000")).toBeInTheDocument();
    expect(screen.getByText("11,998")).toBeInTheDocument();
    expect(screen.getAllByRole("group", { name: "Admin aggregate counts" })).toHaveLength(1);
    expect(screen.getAllByTestId("admin-dashboard-count")).toHaveLength(9);
    expect(screen.getByText(/Completed and failed counts reflect retained Job rows/)).toBeInTheDocument();
  });

  it("does not render fallback zeros after a failed read and supports explicit retry", async () => {
    const api: AdminDashboardApi = {
      read: vi.fn().mockRejectedValueOnce(new Error("private backend detail")).mockResolvedValueOnce(counts),
    };
    render(<AdminDashboard api={api} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Dashboard data is temporarily unavailable.");
    expect(screen.queryByTestId("admin-dashboard-count")).not.toBeInTheDocument();
    expect(screen.queryByText("private backend detail")).not.toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Retry" })));
    expect(await screen.findByText("12,000")).toBeInTheDocument();
    expect(api.read).toHaveBeenCalledTimes(2);
  });
});
