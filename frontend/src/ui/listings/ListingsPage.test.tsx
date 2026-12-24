import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Listing, ListingPage } from "../../api/listings";
import { ListingsApiError } from "../../api/listings";
import { ListingsPage } from "./ListingsPage";
import { FundedPriceEditor } from "./FundedPriceEditor";
import { fakeApi, LISTING_ID, sample, USER_ID } from "./__tests__/fixtures";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const worker = { userId: USER_ID, role: "WORKER" as const };

async function mine() {
  fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "mine" } });
  await screen.findByRole("button", { name: "Edit" });
}

describe("Listings UI with injected session and test API", () => {
  it("keeps a pending PATCH alive across API replacement before authoritative readback", async () => {
    const oldApi = fakeApi();
    const newApi = fakeApi();
    vi.mocked(oldApi.readFundedPrice).mockResolvedValue({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "7" });
    let finishOld!: (value: { listing_version: string; price_version: string; price_per_gpu_second_base_units: string }) => void;
    vi.mocked(oldApi.setFundedPrice).mockImplementation(() => new Promise(resolve => { finishOld = resolve; }));
    vi.mocked(newApi.readFundedPrice)
      .mockRejectedValueOnce(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockResolvedValueOnce({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "8" });
    const props = { listingId: LISTING_ID, sharedBusy: false, acquireMutation: () => () => {}, onClose: vi.fn() };
    const view = render(<FundedPriceEditor {...props} api={oldApi} />);
    fireEvent.change(await screen.findByLabelText("Price per GPU second (base units)"), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    const oldWriteSignal = vi.mocked(oldApi.setFundedPrice).mock.calls[0][3];
    view.rerender(<FundedPriceEditor {...props} api={newApi} />);
    expect(oldWriteSignal?.aborted).toBe(false);
    expect(screen.queryByText("Listing version: 1 · Price version: 1")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set price" })).not.toBeInTheDocument();
    expect(newApi.readFundedPrice).not.toHaveBeenCalled();
    finishOld({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "8" });
    expect(await screen.findByRole("alert")).toHaveTextContent("temporarily unavailable");
    expect(newApi.readFundedPrice).toHaveBeenCalledTimes(1);
    expect(newApi.setFundedPrice).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Refresh stored price" }));
    const input = await screen.findByLabelText("Price per GPU second (base units)");
    expect(input).toHaveValue("8");
    fireEvent.change(input, { target: { value: "9" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    await waitFor(() => expect(newApi.setFundedPrice).toHaveBeenCalledWith(LISTING_ID, "2", "9", expect.anything()));
  });

  it("does not carry old-user price across unmount while the old PATCH remains pending", async () => {
    const oldApi = fakeApi();
    const nextApi = fakeApi();
    vi.mocked(oldApi.readFundedPrice).mockResolvedValue({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "77" });
    let failOld!: (reason: Error) => void;
    vi.mocked(oldApi.setFundedPrice).mockImplementation(() => new Promise((_resolve, reject) => { failOld = reject; }));
    vi.mocked(nextApi.readFundedPrice).mockResolvedValue({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "88" });
    const props = { listingId: LISTING_ID, sharedBusy: false, acquireMutation: () => () => {}, onClose: vi.fn() };
    const oldView = render(<FundedPriceEditor {...props} api={oldApi} />);
    fireEvent.change(await screen.findByLabelText("Price per GPU second (base units)"), { target: { value: "78" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    const oldWriteSignal = vi.mocked(oldApi.setFundedPrice).mock.calls[0][3];
    oldView.unmount();
    expect(oldWriteSignal?.aborted).toBe(false);
    render(<FundedPriceEditor {...props} api={nextApi} />);
    expect(screen.queryByText("77")).not.toBeInTheDocument();
    expect(nextApi.readFundedPrice).not.toHaveBeenCalled();
    failOld(new ListingsApiError("NETWORK_ERROR", 0));
    expect(await screen.findByLabelText("Price per GPU second (base units)")).toHaveValue("88");
    expect(nextApi.readFundedPrice).toHaveBeenCalledTimes(1);
  });
  it("invalidates the previous API context while a replacement GET is pending and then fails", async () => {
    const oldApi = fakeApi();
    const nextApi = fakeApi();
    let finishOld!: (value: { listing_version: string; price_version: string; price_per_gpu_second_base_units: string }) => void;
    let failNext!: (reason: Error) => void;
    vi.mocked(oldApi.readFundedPrice).mockImplementation(() => new Promise(resolve => { finishOld = resolve; }));
    vi.mocked(nextApi.readFundedPrice).mockImplementation(() => new Promise((_resolve, reject) => { failNext = reject; }));
    const props = { listingId: LISTING_ID, sharedBusy: false, acquireMutation: () => () => {}, onClose: vi.fn() };
    const view = render(<FundedPriceEditor {...props} api={oldApi} />);
    await waitFor(() => expect(oldApi.readFundedPrice).toHaveBeenCalledOnce());
    view.rerender(<FundedPriceEditor {...props} api={nextApi} />);
    expect(screen.queryByRole("button", { name: "Set price" })).not.toBeInTheDocument();
    finishOld({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "7" });
    await waitFor(() => expect(nextApi.readFundedPrice).toHaveBeenCalledOnce());
    failNext(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503));
    expect(await screen.findByRole("alert")).toHaveTextContent("temporarily unavailable");
    expect(screen.queryByRole("button", { name: "Set price" })).not.toBeInTheDocument();
    expect(nextApi.setFundedPrice).not.toHaveBeenCalled();
  });

  it("keeps Workspace mutations and editor switching locked through delayed stale reconciliation", async () => {
    const api = fakeApi();
    let failWrite!: (reason: Error) => void;
    let finishRead!: (value: { listing_version: string; price_version: string; price_per_gpu_second_base_units: string }) => void;
    vi.mocked(api.setFundedPrice).mockImplementation(() => new Promise((_resolve, reject) => { failWrite = reject; }));
    vi.mocked(api.readFundedPrice)
      .mockResolvedValueOnce({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "7" })
      .mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve; }));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    fireEvent.change(await screen.findByLabelText("Price per GPU second (base units)"), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(screen.getByRole("button", { name: "Create Listing" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Close" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(api.pause).not.toHaveBeenCalled();
    failWrite(new ListingsApiError("STALE_LISTING_VERSION", 409));
    await waitFor(() => expect(api.readFundedPrice).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: "Create Listing" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Funded price" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Close" })).toBeDisabled();
    finishRead({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "9" });
    expect(await screen.findByRole("alert")).toHaveTextContent("review and edit again");
    await waitFor(() => expect(screen.getByRole("button", { name: "Create Listing" })).toBeEnabled());
    expect(api.setFundedPrice).toHaveBeenCalledTimes(1);
  });

  it("blocks a second PATCH after uncertain outcome and failed reconciliation GET", async () => {
    const api = fakeApi();
    vi.mocked(api.readFundedPrice)
      .mockResolvedValueOnce({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "7" })
      .mockRejectedValueOnce(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503))
      .mockResolvedValueOnce({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "9" });
    vi.mocked(api.setFundedPrice).mockRejectedValueOnce(new ListingsApiError("NETWORK_ERROR", 0));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    fireEvent.change(await screen.findByLabelText("Price per GPU second (base units)"), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Refresh stored price before editing again");
    expect(screen.queryByRole("button", { name: "Set price" })).not.toBeInTheDocument();
    expect(api.setFundedPrice).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Refresh stored price" }));
    await screen.findByLabelText("Price per GPU second (base units)");
    expect(api.readFundedPrice).toHaveBeenCalledTimes(3);
    expect(api.setFundedPrice).toHaveBeenCalledTimes(1);
  });
  it("loads owner funded price, sends exact strings, clears, and keeps Clients read-only", async () => {
    const api = fakeApi();
    vi.mocked(api.readFundedPrice).mockResolvedValue({ listing_version: "9007199254741011", price_version: "5", price_per_gpu_second_base_units: null });
    const view = render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    await screen.findByRole("button", { name: "Funded price" });
    fireEvent.click(screen.getByRole("button", { name: "Funded price" }));
    await screen.findByLabelText("Price per GPU second (base units)");
    fireEvent.change(screen.getByLabelText("Price per GPU second (base units)"), { target: { value: "1208925819614629174706193" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    await waitFor(() => expect(api.setFundedPrice).toHaveBeenCalledWith(LISTING_ID, "9007199254741011", "1208925819614629174706193", expect.anything()));
    await waitFor(() => expect(screen.getByRole("button", { name: "Clear price" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Clear price" }));
    await waitFor(() => expect(api.setFundedPrice).toHaveBeenLastCalledWith(LISTING_ID, "2", null, expect.anything()));
    view.unmount();
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={api} />);
    await screen.findByText("A100 simulated");
    expect(screen.queryByRole("button", { name: "Funded price" })).not.toBeInTheDocument();
  });

  it("refreshes authoritative version after stale write and requires an explicit retry", async () => {
    const api = fakeApi();
    vi.mocked(api.readFundedPrice)
      .mockResolvedValueOnce({ listing_version: "1", price_version: "1", price_per_gpu_second_base_units: "7" })
      .mockResolvedValueOnce({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "9" });
    vi.mocked(api.setFundedPrice).mockRejectedValueOnce(new ListingsApiError("STALE_LISTING_VERSION", 409));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    const input = await screen.findByLabelText("Price per GPU second (base units)");
    fireEvent.change(input, { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("review and edit again");
    expect(input).toHaveValue("9");
    expect(api.setFundedPrice).toHaveBeenCalledTimes(1);
    fireEvent.change(input, { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    await waitFor(() => expect(api.setFundedPrice).toHaveBeenLastCalledWith(LISTING_ID, "2", "10", expect.anything()));
  });

  it("keeps a missing funded read unavailable and never sends a write", async () => {
    const api = fakeApi();
    vi.mocked(api.readFundedPrice).mockRejectedValue(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("temporarily unavailable");
    expect(screen.queryByRole("button", { name: "Set price" })).not.toBeInTheDocument();
    expect(api.setFundedPrice).not.toHaveBeenCalled();
  });

  it("reconciles an uncertain write before another attempt", async () => {
    const api = fakeApi();
    vi.mocked(api.readFundedPrice)
      .mockResolvedValueOnce({ listing_version: "3", price_version: "3", price_per_gpu_second_base_units: "11" })
      .mockResolvedValueOnce({ listing_version: "4", price_version: "4", price_per_gpu_second_base_units: "12" });
    vi.mocked(api.setFundedPrice).mockRejectedValueOnce(new ListingsApiError("DEPENDENCY_UNAVAILABLE", 503));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    const input = await screen.findByLabelText("Price per GPU second (base units)");
    fireEvent.change(input, { target: { value: "12" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("write result is uncertain");
    expect(input).toHaveValue("12");
    expect(api.readFundedPrice).toHaveBeenCalledTimes(2);
    expect(api.setFundedPrice).toHaveBeenCalledTimes(1);
  });

  it("rejects noncanonical input without a write and prevents duplicate submissions while pending", async () => {
    const api = fakeApi();
    let finish!: (value: { listing_version: string; price_version: string; price_per_gpu_second_base_units: string }) => void;
    vi.mocked(api.setFundedPrice).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    render(<ListingsPage session={worker} api={api} initialScope="mine" />);
    fireEvent.click(await screen.findByRole("button", { name: "Funded price" }));
    const input = await screen.findByLabelText("Price per GPU second (base units)");
    fireEvent.change(input, { target: { value: "01" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("canonical positive integer");
    expect(api.setFundedPrice).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "7" } });
    fireEvent.click(screen.getByRole("button", { name: "Set price" }));
    expect(api.setFundedPrice).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
    finish({ listing_version: "2", price_version: "2", price_per_gpu_second_base_units: "7" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Set price" })).toBeEnabled());
  });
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

  it("shows the exact catalog price and does not infer provider readiness", async () => {
    const api = fakeApi();
    const item = sample({ funded_catalog: { price_per_gpu_second_base_units: "9007199254740993", listing_version: "4", price_version: "2", provider_readiness: "UNKNOWN" } });
    vi.mocked(api.list).mockResolvedValue({ items: [item], next_cursor: null });
    vi.mocked(api.get).mockResolvedValue(item);
    render(<ListingsPage session={{ userId: USER_ID, role: "CLIENT" }} api={api} />);
    expect(await screen.findByText("9007199254740993 base units / GPU second")).toBeInTheDocument();
    expect(screen.getByText("Not confirmed")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "View details" }));
    const panel = await screen.findByRole("region", { name: "Listing details" });
    await waitFor(() => expect(within(panel).getByText("9007199254740993 base units / GPU second")).toBeInTheDocument());
    expect(within(panel).getByText("Not confirmed")).toBeInTheDocument();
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
