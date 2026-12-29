import { useCallback, useEffect, useRef, useState } from "react";

import { config } from "../../config";

import type { Listing, ListingInput, ListingScope, ListingStatus, ListingsApi, UserRole } from "../../api/listings";
import { ConfirmDialog, EmptyState, Notice, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import { formatSuccessRate } from "../design-system/format";
import { GpuArt, Icon } from "../design-system/icons";
import { ROLE_NAMES } from "../shell/routes";
import { ListingForm } from "./ListingForm";
import { FundedPriceEditor } from "./FundedPriceEditor";
import "./listings.css";

export interface ListingsSession { userId: string; role: UserRole }
interface Props { session: ListingsSession | null; api: ListingsApi; initialScope?: "mine" | "marketplace" }
type Editor = { kind: "create" } | { kind: "edit"; listing: Listing };

/** The GPU-003 shell supplies its real current-user state and auth-aware API. */
export function ListingsPage({ session, api, initialScope = "marketplace" }: Props) {
  if (!session) return <section className="listings-shell"><h1>Chợ GPU</h1><p>Đăng nhập để xem GPU Listing.</p></section>;
  // A different user/role must never see the preceding user's mine/details/form.
  return <Workspace key={`${session.userId}:${session.role}:${initialScope}`} session={session} api={api} initialScope={session.role === "WORKER" ? initialScope : "marketplace"} />;
}

function failureMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Không tải được Listing.";
}

function gpuAvailability(item: Listing): string {
  if (item.status === "PAUSED") return "Tạm dừng nhận Job mới";
  if (item.available_gpu_count === 0) return "Không còn GPU trống";
  return `${item.available_gpu_count} GPU trống (ảnh chụp)`;
}

const scopeTitles: Record<ListingScope, { title: string; description: string }> = {
  marketplace: { title: "Chợ GPU", description: "So sánh tài nguyên cho Job mô phỏng." },
  mine: { title: "Listing của tôi", description: "Quản lý các GPU Listing bạn cung cấp cho hệ thống mô phỏng." },
  all: { title: "Tất cả Listing", description: "Toàn bộ GPU Listing trong hệ thống, chỉ xem." },
};

function ListingStatusPill({ status }: { status: ListingStatus }) {
  return <StatusPill tone={status === "ACTIVE" ? "success" : "pending"} dot>{status === "ACTIVE" ? "Đang hoạt động" : "Đang tạm dừng"}</StatusPill>;
}

function fundedPriceLabel(item: Listing): string {
  const price = item.funded_catalog?.price_per_gpu_second_base_units;
  return price == null ? "Chưa có dữ liệu" : `${price} đơn vị cơ sở / GPU giây`;
}

function providerReadinessLabel(item: Listing): string {
  const evaluated = item.funded_catalog?.readiness_evaluated_at;
  const suffix = evaluated ? ` (ghi nhận ${evaluated}; có thể thay đổi)` : "";
  switch (item.funded_catalog?.provider_readiness) {
    case "READY": return `Sẵn sàng${suffix}`;
    case "NOT_READY": return `Chưa sẵn sàng${suffix}`;
    default: return `Chưa xác nhận${suffix}`;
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
  const [capacityStale, setCapacityStale] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Listing | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [fundedId, setFundedId] = useState<string | null>(null);
  const [pausing, setPausing] = useState<Listing | null>(null);
  const [busy, setBusy] = useState(false);
  const mutationLock = useRef<symbol | null>(null);
  const mutationController = useRef<AbortController | null>(null);
  const selectionVersion = useRef(0);
  const revealDetail = useRef(false);
  const detailPanel = useRef<HTMLElement | null>(null);
  const cursor = cursors[cursors.length - 1];
  const liveCapacity = config.localDemoAccountsEnabled && scope === "marketplace";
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
    setCapacityStale(false);
    let pending = false;
    async function loadPage(background: boolean) {
      if (pending || (background && document.visibilityState === "hidden")) return;
      pending = true;
      try {
        const page = await api.list({ scope, ...(status ? { status } : {}), limit: 20, cursor }, controller.signal);
        if (!active) return;
        setItems(page.items);
        setNextCursor(page.next_cursor);
        setError(null);
        setCapacityStale(false);
        if (background) {
          setDetail(current => {
            if (!current) return current;
            const latest = page.items.find(item => item.id === current.id);
            return latest ? {
              ...current,
              allocated_gpu_count: latest.allocated_gpu_count,
              available_gpu_count: latest.available_gpu_count,
              total_gpu_count: latest.total_gpu_count,
            } : current;
          });
        }
      } catch (failure) {
        if (active) {
          if (background) setCapacityStale(true);
          else setError(failureMessage(failure));
        }
      } finally {
        pending = false;
        if (active && !background) setLoading(false);
      }
    }
    void loadPage(false);
    const timer = liveCapacity ? window.setInterval(() => void loadPage(true), 3000) : undefined;
    return () => {
      active = false;
      controller.abort();
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, [api, scope, status, cursor, refresh, liveCapacity]);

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

  // The details sit below the list: bring them into view once they are loaded for "Xem chi tiết".
  useEffect(() => {
    if (detail === null || !revealDetail.current) return;
    revealDetail.current = false;
    detailPanel.current?.scrollIntoView?.({ block: "start" });
  }, [detail]);

  function changeStatus(item: Listing) {
    void mutate(signal => item.status === "ACTIVE" ? api.pause(item.id, signal) : api.resume(item.id, signal))
      .catch(failure => { if (!(failure instanceof Error && failure.name === "AbortError")) setError(failureMessage(failure)); });
  }

  function actions(item: Listing) {
    if (session.role !== "WORKER" || scope !== "mine") return null;
    return <>
      <button type="button" className="fx-button" disabled={busy} onClick={() => { setFundedId(null); setEditor({ kind: "edit", listing: item }); }}>Chỉnh sửa</button>
      <button type="button" className="fx-button listings-toggle" disabled={busy} onClick={() => { if (item.status === "ACTIVE") setPausing(item); else changeStatus(item); }}>
        <Icon name={item.status === "ACTIVE" ? "pause" : "play"} />{item.status === "ACTIVE" ? "Tạm dừng" : "Tiếp tục"}
      </button>
      <button type="button" className="fx-button" disabled={busy} onClick={() => { setEditor(null); setFundedId(item.id); }}>Giá thanh toán</button>
    </>;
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
        crumbs={[ROLE_NAMES[session.role], scopeTitles[scope].title]}
        title={scopeTitles[scope].title}
        description={scopeTitles[scope].description}
        actions={session.role === "WORKER" ? <button type="button" className="fx-button fx-button--primary" disabled={busy} onClick={() => { setFundedId(null); setEditor({ kind: "create" }); }}><Icon name="plus" />Tạo Listing</button> : undefined}
      />
      <Notice>{liveCapacity
        ? capacityStale
          ? "Tạm thời chưa cập nhật được. Đang hiển thị số GPU của lần tải gần nhất."
          : "Số GPU bận và còn trống tự cập nhật mỗi 3 giây. Đặt thuê để hệ thống kiểm tra và giữ GPU."
        : "Số GPU còn trống là ảnh chụp tại thời điểm xem, chưa phải đặt chỗ."}</Notice>
      {isProvider && !loading && !error && <section className="listings-overview" aria-label="Tổng hợp Listing trên trang này">
        <div className="fx-stats">
          <StatCard icon="play" tone="success" label="Đang nhận Job" value={activeOnPage} />
          <StatCard icon="pause" tone="pending" label="Tạm dừng" value={pausedOnPage} />
          <StatCard icon="chip" label="GPU còn trống" value={availableOnPage} />
        </div>
        <p className="fx-hint">Tính trên {items.length} Listing của trang đã tải, không phải tổng tài khoản.</p>
      </section>}
      {error && <p role="alert" className="listings-error">{error}</p>}
      {editor && <ListingForm key={editor.kind === "edit" ? editor.listing.id : "new"} listing={editor.kind === "edit" ? editor.listing : undefined} busy={busy} onSubmit={save} onCancel={() => setEditor(null)} />}
      {fundedId && <FundedPriceEditor key={fundedId} listingId={fundedId} api={api} sharedBusy={busy} acquireMutation={acquireMutation} onClose={() => setFundedId(null)} />}
      <div className="listings-layout">
        <Surface className="listings-toolbar" aria-label="Bộ lọc Listing">
          <SectionHeading icon="filter" title="Bộ lọc" />
          <label>Phạm vi<select value={scope} disabled={busy} onChange={event => { setScope(event.target.value as ListingScope); setStatus(""); changeSelection(null); setEditor(null); setFundedId(null); setCursors([undefined]); }}>
            <option value="marketplace">Chợ GPU</option>
            {session.role === "WORKER" && <option value="mine">Listing của tôi</option>}
            {session.role === "ADMIN" && <option value="all">Tất cả Listing</option>}
          </select></label>
          {scope !== "marketplace" && <label>Trạng thái<select value={status} disabled={busy} onChange={event => { setStatus(event.target.value as ListingStatus | ""); changeSelection(null); setFundedId(null); setCursors([undefined]); }}>
            <option value="">Tất cả trạng thái</option><option value="ACTIVE">Đang hoạt động</option><option value="PAUSED">Đang tạm dừng</option>
          </select></label>}
          <label>Model GPU trên trang này<input type="search" value={modelFilter} onChange={event => { setModelFilter(event.target.value); changeSelection(null); }} placeholder="Tìm trong trang đã tải" /></label>
          <label>Nhà cung cấp trên trang này<input type="search" value={providerFilter} onChange={event => { setProviderFilter(event.target.value); changeSelection(null); }} placeholder="Tìm trong trang đã tải" /></label>
          <button type="button" className="fx-button" disabled={loading || busy} onClick={resetPage}><Icon name="refresh" />Làm mới</button>
        </Surface>
        <div className="listings-results">
          {loading && <p role="status">Đang tải Listing…</p>}
          {!loading && !error && items.length === 0 && <EmptyState icon="layers" title="Không có Listing phù hợp." />}
          {!loading && !error && items.length > 0 && visibleItems.length === 0 && <EmptyState icon="search" title="Không có Listing phù hợp trên trang này. Hãy xóa bộ lọc hoặc chuyển trang." />}
          <section className="listings-grid" aria-label="Danh sách GPU Listing" aria-busy={loading}>
            {visibleItems.map(item => <article className="listings-card" key={item.id}>
              <GpuArt />
              <div className="listings-card-main">
                <h2>{item.gpu_model}</h2>
                <ListingStatusPill status={item.status} />
                <dl><dt>VRAM</dt><dd>{item.vram_gb} GB</dd><dt>Còn trống</dt><dd>{item.available_gpu_count} / {item.total_gpu_count}</dd>{liveCapacity && <><dt>Đang bận</dt><dd>{item.allocated_gpu_count}</dd></>}<dt>Khả dụng</dt><dd>{gpuAvailability(item)}</dd></dl>
              </div>
              <div className="listings-card-side">
                <p className="listings-provider-name"><Icon name="user" />Worker: {item.worker.display_name}</p>
                <dl><dt>Uy tín (tỷ lệ thành công)</dt><dd>{formatSuccessRate(item.worker.reputation.success_rate)}</dd><dt>Giá mô phỏng/giờ</dt><dd>{item.mock_price_per_hour ?? "Chưa đặt"}</dd><dt>Giá thanh toán</dt><dd>{fundedPriceLabel(item)}</dd><dt>Nhà cung cấp sẵn sàng</dt><dd>{providerReadinessLabel(item)}</dd></dl>
              </div>
              <div className="listings-actions">
                <button type="button" className="fx-button fx-button--primary" onClick={() => { revealDetail.current = true; changeSelection(item.id); }}>Xem chi tiết</button>
                {actions(item)}
              </div>
            </article>)}
          </section>
          <nav className="listings-pagination" aria-label="Phân trang">
            <button type="button" className="fx-button" disabled={cursors.length === 1 || loading || busy} onClick={() => { changeSelection(null); setCursors(values => values.slice(0, -1)); }}>Trang trước</button>
            <span>Trang {cursors.length}</span>
            <button type="button" className="fx-button" disabled={!nextCursor || loading || busy} onClick={() => { if (nextCursor) { changeSelection(null); setCursors(values => [...values, nextCursor]); } }}>Trang sau</button>
          </nav>
        </div>
      </div>
      {selectedId && <section
        className="fx-surface listings-panel" aria-labelledby="listing-detail-title" ref={detailPanel}
      >
        <SectionHeading icon="layers" title="Chi tiết GPU" id="listing-detail-title"><button type="button" className="fx-button" onClick={() => changeSelection(null)}>Đóng chi tiết</button></SectionHeading>
        {detailError && <p role="alert" className="listings-error">{detailError}</p>}
        {!detail && !detailError && <p role="status">Đang tải chi tiết…</p>}
        {detail && <div className="listings-detail">
          <div className="listings-detail-art"><GpuArt /></div>
          <div>
            <h3>{detail.gpu_model}</h3>
            <ListingStatusPill status={detail.status} />
            <dl><dt>VRAM</dt><dd>{detail.vram_gb} GB</dd><dt>Tổng GPU</dt><dd>{detail.total_gpu_count}</dd><dt>{liveCapacity ? "Đang bận" : "Đã phân bổ"}</dt><dd>{detail.allocated_gpu_count}</dd><dt>Khả dụng</dt><dd>{gpuAvailability(detail)}</dd><dt>Worker</dt><dd>{detail.worker.display_name}</dd><dt>Uy tín (tỷ lệ thành công)</dt><dd>{formatSuccessRate(detail.worker.reputation.success_rate)}</dd></dl>
          </div>
          <div className="listings-detail-price">
            <h3>Giá</h3>
            <dl><dt>Giá mô phỏng/giờ</dt><dd>{detail.mock_price_per_hour ?? "Chưa đặt"}</dd><dt>Giá thanh toán</dt><dd>{fundedPriceLabel(detail)}</dd><dt>Nhà cung cấp sẵn sàng</dt><dd>{providerReadinessLabel(detail)}</dd></dl>
            <p className="fx-hint">Giá mô phỏng chỉ dùng cho mô phỏng.</p>
            {session.role === "CLIENT" && detail.accepting_jobs && <a className="fx-action-link fx-action-link--primary" href={`#/jobs?listing=${encodeURIComponent(detail.id)}`}>Thuê GPU này<Icon name="arrow" /></a>}
          </div>
          <p className="listings-detail-note">{detail.accepting_jobs ? "Listing đang nhận Job mới." : "Listing đang tạm dừng, không nhận Job mới."} Số GPU còn trống là ảnh chụp, không phải giữ chỗ GPU; hệ thống kiểm tra lại khi gửi.</p>
        </div>}
      </section>}
      {scope === "marketplace" && <Notice tone="brand" title="Giá thanh toán và báo giá: chờ tích hợp">Giá mô phỏng chỉ dùng cho mô phỏng, không phải báo giá thanh toán. Trạng thái sẵn sàng và báo giá chưa khả dụng cho tới khi nhà cung cấp được kết nối.</Notice>}
      {pausing && <ConfirmDialog
        title="Tạm dừng Listing?"
        confirmLabel="Xác nhận tạm dừng"
        onClose={() => setPausing(null)}
        onConfirm={() => { setPausing(null); changeStatus(pausing); }}
      >
        <p>{pausing.gpu_model}: chặn Job mới; Job đang chạy vẫn tiếp tục cho đến khi hoàn tất.</p>
      </ConfirmDialog>}
    </section>
  );
}
