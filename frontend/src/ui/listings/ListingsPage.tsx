import { useCallback, useEffect, useRef, useState } from "react";

import type { Listing, ListingInput, ListingScope, ListingStatus, ListingsApi, UserRole } from "../../api/listings";
import { PageIntro, StatusPill, Surface } from "../design-system/components";
import { ListingForm } from "./ListingForm";
import { FundedPriceEditor } from "./FundedPriceEditor";
import "./listings.css";

export interface ListingsSession { userId: string; role: UserRole }
interface Props { session: ListingsSession | null; api: ListingsApi; initialScope?: "mine" | "marketplace" }
type Editor = { kind: "create" } | { kind: "edit"; listing: Listing };

/** The GPU-003 shell supplies its real current-user state and auth-aware API. */
export function ListingsPage({ session, api, initialScope = "marketplace" }: Props) {
  if (!session) return <section className="listings-shell"><h1>GPU Listings</h1><p>Sign in to view GPU Listings.</p></section>;
  // A different user/role must never see the preceding user's mine/details/form.
  return <Workspace key={`${session.userId}:${session.role}:${initialScope}`} session={session} api={api} initialScope={session.role === "WORKER" ? initialScope : "marketplace"} />;
}

function failureMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unable to load listings.";
}

function gpuAvailability(item: Listing): string {
  if (item.status === "PAUSED") return "Paused for new jobs";
  if (item.available_gpu_count === 0) return "No free GPUs";
  return `${item.available_gpu_count} free (snapshot)`;
}

function fundedPriceLabel(item: Listing): string {
  const price = item.funded_catalog?.price_per_gpu_second_base_units;
  return price == null ? "Unavailable to shoppers" : `${price} base units / GPU second`;
}

function providerReadinessLabel(item: Listing): string {
  const evaluated = item.funded_catalog?.readiness_evaluated_at;
  const suffix = evaluated ? ` (observed ${evaluated}; may change)` : "";
  switch (item.funded_catalog?.provider_readiness) {
    case "READY": return `Ready${suffix}`;
    case "NOT_READY": return `Not ready${suffix}`;
    default: return `Not confirmed${suffix}`;
  }
}

function Workspace({ session, api, initialScope }: { session: ListingsSession; api: ListingsApi; initialScope: "mine" | "marketplace" }) {
  const [scope, setScope] = useState<ListingScope>(initialScope);
  const [status, setStatus] = useState<ListingStatus | "">("");
  const [modelFilter, setModelFilter] = useState("");
  const [providerFilter, setProviderFilter] = useState("");
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [items, setItems] = useState<Listing[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Listing | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [fundedId, setFundedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const mutationLock = useRef<symbol | null>(null);
  const mutationController = useRef<AbortController | null>(null);
  const selectionVersion = useRef(0);
  const cursor = cursors[cursors.length - 1];
  const visibleItems = items.filter(item =>
    item.gpu_model.toLocaleLowerCase().includes(modelFilter.trim().toLocaleLowerCase())
    && item.worker.display_name.toLocaleLowerCase().includes(providerFilter.trim().toLocaleLowerCase()));
  const isProvider = session.role === "WORKER" && scope === "mine";
  const activeOnPage = items.filter(item => item.status === "ACTIVE").length;
  const pausedOnPage = items.length - activeOnPage;
  const availableOnPage = items.reduce((total, item) => total + item.available_gpu_count, 0);

  useEffect(() => () => mutationController.current?.abort(), []);

  const acquireMutation = useCallback((): (() => void) | null => {
    if (mutationLock.current !== null) return null;
    const owner = Symbol("listing-mutation");
    mutationLock.current = owner;
    setBusy(true);
    return () => {
      if (mutationLock.current === owner) {
        mutationLock.current = null;
        setBusy(false);
      }
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setLoading(true);
    setError(null);
    setItems([]);
    setNextCursor(null);
    api.list({ scope, ...(status ? { status } : {}), limit: 20, cursor }, controller.signal)
      .then(page => { if (active) { setItems(page.items); setNextCursor(page.next_cursor); } })
      .catch(failure => { if (active && !controller.signal.aborted) setError(failureMessage(failure)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; controller.abort(); };
  }, [api, scope, status, cursor, refresh]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setDetail(null);
    setDetailError(null);
    if (selectedId) {
      api.get(selectedId, controller.signal)
        .then(value => { if (active) setDetail(value); })
        .catch(failure => { if (active && !controller.signal.aborted) setDetailError(failureMessage(failure)); });
    }
    return () => { active = false; controller.abort(); };
  }, [api, selectedId, refresh]);

  function resetPage() { setCursors([undefined]); setRefresh(value => value + 1); }

  function changeSelection(id: string | null) {
    selectionVersion.current += 1;
    setSelectedId(id);
  }

  async function mutate(action: (signal: AbortSignal) => Promise<Listing>): Promise<void> {
    const release = acquireMutation();
    if (!release) return;
    const controller = new AbortController();
    mutationController.current = controller;
    const selectionVersionAtStart = selectionVersion.current;
    setError(null);
    try {
      const result = await action(controller.signal);
      if (!controller.signal.aborted) {
        setEditor(null);
        if (selectionVersion.current === selectionVersionAtStart) setSelectedId(result.id);
        if (editor?.kind === "create") { setScope("mine"); setStatus(""); }
        resetPage();
      }
    } finally {
      release();
    }
  }

  function actions(item: Listing) {
    if (session.role !== "WORKER" || scope !== "mine") return null;
    return <div className="listings-actions">
      <button type="button" disabled={busy} onClick={() => { setFundedId(null); setEditor({ kind: "edit", listing: item }); }}>Edit</button>
      <button type="button" disabled={busy} onClick={() => {
        void mutate(signal => item.status === "ACTIVE" ? api.pause(item.id, signal) : api.resume(item.id, signal))
          .catch(failure => { if (!(failure instanceof Error && failure.name === "AbortError")) setError(failureMessage(failure)); });
      }}>{item.status === "ACTIVE" ? "Pause" : "Resume"}</button>
      <button type="button" disabled={busy} onClick={() => { setEditor(null); setFundedId(item.id); }}>Funded price</button>
    </div>;
  }

  async function save(input: ListingInput | Partial<ListingInput>) {
    if (!editor) return;
    await mutate(signal => editor.kind === "create"
      ? api.create(input as ListingInput, signal)
      : api.patch(editor.listing.id, input, signal));
  }

  return (
    <section className="listings-shell">
      <PageIntro
        eyebrow={isProvider ? "Provider workspace" : "Explore available compute"}
        title="GPU Listings"
        description={isProvider ? "Manage your simulated GPU resources using live Listings data." : "Explore simulated GPUs accepting jobs. Available capacity is a snapshot taken when the page loads."}
        actions={session.role === "WORKER" ? <button type="button" className="listings-primary" disabled={busy} onClick={() => { setFundedId(null); setEditor({ kind: "create" }); }}>Create Listing</button> : undefined}
      />
      {isProvider && !loading && !error && <section className="listings-overview" aria-label="Provider dashboard — current page">
        <Surface className="listings-metric"><span>Active</span><strong>{activeOnPage}</strong></Surface>
        <Surface className="listings-metric"><span>Paused</span><strong>{pausedOnPage}</strong></Surface>
        <Surface className="listings-metric"><span>Available GPUs</span><strong>{availableOnPage}</strong></Surface>
        <p>Based on {items.length} Listings on this loaded page, not your account total.</p>
      </section>}
      {scope === "marketplace" && <Surface className="listings-future">
        <div><p className="fx-eyebrow">Marketplace preview</p><h2>Funded pricing and quote</h2><p>These Listings use the current API. Mock price is for simulation only, not a payment quote. Funded readiness and quote are unavailable until their providers are connected.</p></div>
        <StatusPill tone="pending" dot>Integration pending</StatusPill>
      </Surface>}
      <Surface className="listings-toolbar" aria-label="Listing filters">
        <label>Scope<select value={scope} disabled={busy} onChange={event => { setScope(event.target.value as ListingScope); setStatus(""); changeSelection(null); setEditor(null); setFundedId(null); setCursors([undefined]); }}>
          <option value="marketplace">Marketplace</option>
          {session.role === "WORKER" && <option value="mine">My Listings</option>}
          {session.role === "ADMIN" && <option value="all">All Listings</option>}
        </select></label>
        {scope !== "marketplace" && <label>Status<select value={status} disabled={busy} onChange={event => { setStatus(event.target.value as ListingStatus | ""); changeSelection(null); setFundedId(null); setCursors([undefined]); }}>
          <option value="">All statuses</option><option value="ACTIVE">ACTIVE</option><option value="PAUSED">PAUSED</option>
        </select></label>}
        <label>GPU model on this page<input type="search" value={modelFilter} onChange={event => { setModelFilter(event.target.value); changeSelection(null); }} placeholder="Search loaded page" /></label>
        <label>Provider on this page<input type="search" value={providerFilter} onChange={event => { setProviderFilter(event.target.value); changeSelection(null); }} placeholder="Search loaded page" /></label>
        <button type="button" disabled={loading || busy} onClick={resetPage}>Refresh</button>
      </Surface>
      {editor && <ListingForm key={editor.kind === "edit" ? editor.listing.id : "new"} listing={editor.kind === "edit" ? editor.listing : undefined} busy={busy} onSubmit={save} onCancel={() => setEditor(null)} />}
      {fundedId && <FundedPriceEditor key={fundedId} listingId={fundedId} api={api} sharedBusy={busy} acquireMutation={acquireMutation} onClose={() => setFundedId(null)} />}
      {error && <p role="alert" className="listings-error">{error}</p>}
      {loading && <p role="status">Loading Listings…</p>}
      {!loading && !error && items.length === 0 && <p>No matching Listings.</p>}
      {!loading && !error && items.length > 0 && visibleItems.length === 0 && <p>No matching Listing on this page. Clear the filters or switch pages.</p>}
      <section className="listings-grid" aria-label="GPU Listings" aria-busy={loading}>
        {visibleItems.map(item => <article className="listings-card" key={item.id}>
          <div className="listings-card-heading"><h2>{item.gpu_model}</h2><StatusPill tone={item.status === "ACTIVE" ? "success" : "pending"} dot>{item.status}</StatusPill></div>
          <p className="listings-provider-name">Provider: {item.worker.display_name}</p>
          <div className="listings-capacity" role="img" aria-label={`${item.available_gpu_count} of ${item.total_gpu_count} GPUs available`}><span style={{ width: `${Math.min(100, item.available_gpu_count / item.total_gpu_count * 100)}%` }} /></div>
          <dl><dt>VRAM</dt><dd>{item.vram_gb} GB</dd><dt>Available GPUs</dt><dd>{item.available_gpu_count} / {item.total_gpu_count}</dd><dt>GPU availability</dt><dd>{gpuAvailability(item)}</dd><dt>Provider success rate</dt><dd>{item.worker.reputation.success_rate ?? "No rated jobs"}</dd><dt>Funded price</dt><dd>{fundedPriceLabel(item)}</dd><dt>Provider readiness</dt><dd>{providerReadinessLabel(item)}</dd><dt>Mock price/hour</dt><dd>{item.mock_price_per_hour ?? "Not set"}</dd></dl>
          <p className="listings-muted">{item.status === "PAUSED" ? "Paused for new jobs." : item.available_gpu_count === 0 ? "No unallocated GPUs in this snapshot." : "Unallocated GPUs shown are a snapshot, not a reservation."}</p>
          <button type="button" onClick={() => changeSelection(item.id)}>View details</button>
          {actions(item)}
        </article>)}
      </section>
      <nav className="listings-actions" aria-label="Pagination">
        <button type="button" disabled={cursors.length === 1 || loading || busy} onClick={() => { changeSelection(null); setCursors(values => values.slice(0, -1)); }}>Previous page</button>
        <span>Page {cursors.length}</span>
        <button type="button" disabled={!nextCursor || loading || busy} onClick={() => { if (nextCursor) { changeSelection(null); setCursors(values => [...values, nextCursor]); } }}>Next page</button>
      </nav>
      {selectedId && <section className="listings-panel" aria-labelledby="listing-detail-title">
        <div className="listings-card-heading"><h2 id="listing-detail-title">Listing details</h2><button type="button" onClick={() => changeSelection(null)}>Close details</button></div>
        {detailError && <p role="alert" className="listings-error">{detailError}</p>}
        {!detail && !detailError && <p role="status">Loading details…</p>}
        {detail && <>
          <h3>{detail.gpu_model}</h3><p>{detail.worker.display_name} · {detail.status}</p>
          <dl><dt>VRAM</dt><dd>{detail.vram_gb} GB</dd><dt>Total GPUs</dt><dd>{detail.total_gpu_count}</dd><dt>Allocated</dt><dd>{detail.allocated_gpu_count}</dd><dt>GPU availability</dt><dd>{gpuAvailability(detail)}</dd><dt>Funded price</dt><dd>{fundedPriceLabel(detail)}</dd><dt>Provider readiness</dt><dd>{providerReadinessLabel(detail)}</dd><dt>Mock price/hour</dt><dd>{detail.mock_price_per_hour ?? "Not set"}</dd><dt>Reputation (success rate)</dt><dd>{detail.worker.reputation.success_rate ?? "N/A"}</dd></dl>
          <p>{detail.accepting_jobs ? "Listing is accepting new jobs." : "Listing is paused for new jobs."} Available capacity is a snapshot, not a GPU reservation.</p>
          <p className="listings-muted">Mock price is for simulation only.</p>
        </>}
      </section>}
    </section>
  );
}
