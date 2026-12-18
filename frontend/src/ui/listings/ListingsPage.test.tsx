import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Listing, ListingPage } from "../../api/listings";
import { ListingsApiError } from "../../api/listings";
import { ListingsPage } from "./ListingsPage";
import { fakeApi, LISTING_ID, sample, USER_ID } from "./__tests__/fixtures";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const worker = { userId: USER_ID, role: "WORKER" as const };

async function mine() {
  fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "mine" } });
  await screen.findByRole("button", { name: "Edit" });
}

describe("Listings UI with injected session and test API", () => {
  it("filters only the loaded page by provider and shows actual reputation and availability", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [
      sample(),
      sample({ id: "44444444-4444-4444-8444-444444444444", gpu_model: "H100 simulated", available_gpu_count: 0, allocated_gpu_count: 8,
        worker: { id: "55555555-5555-4555-8555-555555555555", display_name: "Second Provider", reputation: { successful_jobs: 0, worker_fault_jobs: 0, success_rate: null } } }),
    ], next_cursor: null });
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={api} />);
    await screen.findByText("H100 simulated");
    fireEvent.change(screen.getByLabelText("Provider on this page"), { target: { value: "second" } });
    expect(screen.queryByText("A100 simulated")).not.toBeInTheDocument();
    expect(screen.getByText("Provider: Second Provider")).toBeInTheDocument();
    expect(screen.getByText("No rated jobs")).toBeInTheDocument();
    expect(screen.getByText("No unallocated GPUs in this snapshot.")).toBeInTheDocument();
    expect(api.list).toHaveBeenCalledTimes(1);
  });
  it("separates GPU capacity from funded price and Provider readiness", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [
      sample(),
      sample({ id: "44444444-4444-4444-8444-444444444444", gpu_model: "Paused GPU", status: "PAUSED", accepting_jobs: false, available_gpu_count: 2, allocated_gpu_count: 6 }),
      sample({ id: "66666666-6666-4666-8666-666666666666", gpu_model: "Full GPU", available_gpu_count: 0, allocated_gpu_count: 8 }),
    ], next_cursor: null });
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={api} />);
    await screen.findByText("Full GPU");
    const cards = screen.getAllByRole("article");
    expect(within(cards[0]).getByText("5 free (snapshot)")).toBeInTheDocument();
    expect(within(cards[1]).getByText("Paused for new jobs")).toBeInTheDocument();
    expect(within(cards[2]).getByText("No free GPUs")).toBeInTheDocument();
    for (const card of cards) {
      expect(within(card).getByText("Unavailable to shoppers")).toBeInTheDocument();
      expect(within(card).getByText("Not confirmed")).toBeInTheDocument();
    }
    expect(api.get).not.toHaveBeenCalled();
  });
  it("opens a Worker provider deep link in My Listings without exposing mine to a Client", async () => {
    const workerApi = fakeApi();
    const view = render(<ListingsPage session={worker} api={workerApi} initialScope="mine" />);
    await screen.findByText("A100 simulated");
    expect(screen.getByLabelText("Scope")).toHaveValue("mine");
    expect(workerApi.list).toHaveBeenCalledWith(expect.objectContaining({ scope: "mine" }), expect.anything());
    view.unmount();

    const clientApi = fakeApi();
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={clientApi} initialScope="mine" />);
    await screen.findByText("A100 simulated");
    expect(screen.getByLabelText("Scope")).toHaveValue("marketplace");
    expect(clientApi.list).toHaveBeenCalledWith(expect.objectContaining({ scope: "marketplace" }), expect.anything());
  });
  it("labels quote and pricing as pending while marketplace data comes from the current API", async () => {
    const api = fakeApi();
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={api} />);
    await screen.findByText("A100 simulated");
    expect(api.list).toHaveBeenCalledWith(expect.objectContaining({ scope: "marketplace" }), expect.anything());
    expect(screen.getByText(/not a payment quote/)).toBeInTheDocument();
    expect(screen.getByText("Integration pending")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /quote|payment/i })).not.toBeInTheDocument();
  });

  it("shows only loaded-page Provider metrics and filters only that page", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [sample(), sample({ id: "44444444-4444-4444-8444-444444444444", gpu_model: "H100 simulated", status: "PAUSED", accepting_jobs: false, available_gpu_count: 2, allocated_gpu_count: 6 })], next_cursor: "another-page" });
    render(<ListingsPage session={worker} api={api} />);
    fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "mine" } });
    await screen.findByText("H100 simulated");
    const dashboard = screen.getByRole("region", { name: "Provider dashboard — current page" });
    expect(dashboard).toHaveTextContent("Based on 2 Listings on this loaded page");
    expect(dashboard).toHaveTextContent("Available GPUs7");
    fireEvent.change(screen.getByLabelText("GPU model on this page"), { target: { value: "h100" } });
    expect(screen.queryByText("A100 simulated")).not.toBeInTheDocument();
    expect(screen.getByText("H100 simulated")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next page" })).toBeEnabled();
    expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ scope: "mine" }), expect.anything());
  });

  it("requires the real shell session instead of offering a fake login", () => {
    const api = fakeApi();
    render(<ListingsPage session={null} api={api} />);
    expect(screen.getByText(/Sign in to view/)).toBeInTheDocument();
    expect(api.list).not.toHaveBeenCalled();
  });

  it.each(["CLIENT", "ADMIN"] as const)("keeps %s read-only", async role => {
    const api = fakeApi();
    render(<ListingsPage session={{ userId: USER_ID, role }} api={api} />);
    await screen.findByText("A100 simulated");
    expect(screen.queryByRole("button", { name: "Create Listing" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    if (role === "ADMIN") {
      fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "all" } });
      await waitFor(() => expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ scope: "all" }), expect.anything()));
    }
  });

  it("shows details, exact mock price, reputation and snapshot caveat", async () => {
    const api = fakeApi();
    render(<ListingsPage session={worker} api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "View details" }));
    await screen.findByText("0.7000");
    expect(api.get).toHaveBeenCalledWith(LISTING_ID, expect.anything());
    expect(screen.getByText(/not a GPU reservation/)).toBeInTheDocument();
    expect(screen.getAllByText("12.50")).toHaveLength(2);
  });

  it("creates a Listing using strict integer fields and an exact decimal string", async () => {
    const api = fakeApi();
    render(<ListingsPage session={worker} api={api} />);
    fireEvent.click(screen.getByRole("button", { name: "Create Listing" }));
    fireEvent.change(screen.getByLabelText("GPU model"), { target: { value: " A100 " } });
    fireEvent.change(screen.getByLabelText("VRAM (GB)"), { target: { value: "80" } });
    fireEvent.change(screen.getByLabelText("Total GPUs"), { target: { value: "8" } });
    fireEvent.change(screen.getByLabelText("Mock price/hour (optional)"), { target: { value: "12.50" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Listing" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({ gpu_model: "A100", vram_gb: 80, total_gpu_count: 8, mock_price_per_hour: "12.50" }, expect.anything()));
    await waitFor(() => expect(screen.getByLabelText("Scope")).toHaveValue("mine"));
  });

  it.each(["1.5", "1e2", "0", "-1", "2147483648"])("rejects invalid integer input %s before sending", async value => {
    const api = fakeApi();
    render(<ListingsPage session={worker} api={api} />);
    fireEvent.click(screen.getByRole("button", { name: "Create Listing" }));
    fireEvent.change(screen.getByLabelText("GPU model"), { target: { value: "A100" } });
    fireEvent.change(screen.getByLabelText("VRAM (GB)"), { target: { value } });
    fireEvent.change(screen.getByLabelText("Total GPUs"), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Listing" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("positive integers");
    expect(api.create).not.toHaveBeenCalled();
  });

  it("sends only changed PATCH fields, including null to clear price", async () => {
    const api = fakeApi();
    render(<ListingsPage session={worker} api={api} />);
    await mine();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Mock price/hour (optional)"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Listing" }));
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith(LISTING_ID, { mock_price_per_hour: null }, expect.anything()));
  });

  it("keeps the edit form and original data on capacity conflict", async () => {
    const api = fakeApi();
    vi.mocked(api.patch).mockRejectedValue(new ListingsApiError("LISTING_CAPACITY_BELOW_ALLOCATED", 409));
    render(<ListingsPage session={worker} api={api} />);
    await mine();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Total GPUs"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Listing" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already allocated");
    expect(screen.getByRole("heading", { name: "Edit Listing" })).toBeInTheDocument();
    expect(screen.getByText("5 / 8")).toBeInTheDocument();
  });

  it("prevents duplicate pause submissions while waiting for the server", async () => {
    const api = fakeApi();
    let finish!: (value: Listing) => void;
    vi.mocked(api.pause).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    render(<ListingsPage session={worker} api={api} />);
    await mine();
    const pause = screen.getByRole("button", { name: "Pause" });
    fireEvent.click(pause);
    fireEvent.click(pause);
    expect(api.pause).toHaveBeenCalledOnce();
    expect(pause).toBeDisabled();
    finish(sample({ status: "PAUSED", accepting_jobs: false }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Pause" })).not.toBeDisabled());
  });

  it("uses opaque cursors for next/previous pages", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [sample()], next_cursor: "opaque-next-page" });
    render(<ListingsPage session={worker} api={api} />);
    await screen.findByText("A100 simulated");
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "opaque-next-page" }), expect.anything()));
    await screen.findByText("A100 simulated");
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    await waitFor(() => expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: undefined }), expect.anything()));
  });

  it("closes stale Listing details when the status filter or page changes", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [sample()], next_cursor: "opaque-next-page" });
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    await screen.findByText("A100 simulated");
    fireEvent.click(screen.getByRole("button", { name: "View details" }));
    await screen.findByRole("heading", { name: "Listing details" });

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "PAUSED" } });
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();

    fireEvent.click(await screen.findByRole("button", { name: "View details" }));
    await screen.findByRole("heading", { name: "Listing details" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Next page" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();
  });

  it("closes Listing details when returning to the previous page", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValue({ items: [sample()], next_cursor: "opaque-next-page" });
    render(<ListingsPage session={worker} api={api} />);
    await screen.findByText("A100 simulated");
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "opaque-next-page" }), expect.anything()));
    fireEvent.click(await screen.findByRole("button", { name: "View details" }));
    await screen.findByRole("heading", { name: "Listing details" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Previous page" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();
  });

  it.each(["GPU model on this page", "Provider on this page"])("does not reopen hidden details after a delayed Pause when %s changes", async filter => {
    const api = fakeApi();
    let finish!: (value: Listing) => void;
    vi.mocked(api.pause).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "View details" }));
    await screen.findByRole("heading", { name: "Listing details" });
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(api.pause).toHaveBeenCalledOnce();
    fireEvent.change(screen.getByLabelText(filter), { target: { value: "not on this page" } });
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();
    finish(sample({ status: "PAUSED", accepting_jobs: false }));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    await screen.findByText("No matching Listing on this page. Clear the filters or switch pages.");
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();
  });

  it("opens updated details after Pause when the user has not changed selection", async () => {
    const api = fakeApi();
    let finish!: (value: Listing) => void;
    vi.mocked(api.pause).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    finish(sample({ status: "PAUSED", accepting_jobs: false }));
    await screen.findByRole("heading", { name: "Listing details" });
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(LISTING_ID, expect.anything()));
  });

  it.each(["GPU model on this page", "Provider on this page"])("closes hidden Listing details when %s changes", async filter => {
    const api = fakeApi();
    render(<ListingsPage session={worker} api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "View details" }));
    await screen.findByRole("heading", { name: "Listing details" });
    fireEvent.change(screen.getByLabelText(filter), { target: { value: "not on this page" } });
    expect(screen.queryByRole("heading", { name: "Listing details" })).not.toBeInTheDocument();
  });

  it("does not restore stale data after a scope change or logout", async () => {
    const api = fakeApi();
    let finishFirst!: (value: ListingPage) => void;
    vi.mocked(api.list).mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve; }))
      .mockResolvedValue({ items: [sample({ gpu_model: "Current private Listing" })], next_cursor: null });
    const view = render(<ListingsPage session={worker} api={api} />);
    fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "mine" } });
    await screen.findByText("Current private Listing");
    finishFirst({ items: [sample({ gpu_model: "Stale previous data" })], next_cursor: null });
    await waitFor(() => expect(screen.queryByText("Stale previous data")).not.toBeInTheDocument());
    view.rerender(<ListingsPage session={null} api={api} />);
    expect(screen.queryByText("Current private Listing")).not.toBeInTheDocument();
  });

  it("shows empty and failure states without creating hardcoded Listings", async () => {
    const api = fakeApi();
    vi.mocked(api.list).mockResolvedValueOnce({ items: [], next_cursor: null })
      .mockRejectedValueOnce(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503));
    render(<ListingsPage session={worker} api={api} />);
    await screen.findByText("No matching Listings.");
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("temporarily unavailable");
    expect(screen.queryByText("A100 simulated")).not.toBeInTheDocument();
  });
});
