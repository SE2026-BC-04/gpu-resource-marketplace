import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { ListingsApiError } from "../../api/listings";
import type { FundedPriceSnapshot, ListingsApi } from "../../api/listings";
import { SectionHeading } from "../design-system/components";

const maxUint256 = String(2n ** 256n - 1n);
// A browser request may still commit on the server after the editor unmounts.
// Keep an in-flight PATCH alive; a replacement editor waits for its settlement
// before reading the stored version.
// This carries no account data or price across session changes.
const pendingWrites = new Map<string, Promise<void>>();

function validPrice(value: string): boolean {
  return /^[1-9][0-9]*$/.test(value)
    && (value.length < maxUint256.length || (value.length === maxUint256.length && value <= maxUint256));
}

/** Worker-only editor. Every attempt is fenced by an authoritative version read. */
export function FundedPriceEditor({ listingId, api, sharedBusy, acquireMutation, onClose }: {
  listingId: string; api: ListingsApi; sharedBusy: boolean;
  acquireMutation: () => (() => void) | null; onClose: () => void;
}) {
  const [loaded, setLoaded] = useState<{ api: ListingsApi; listingId: string; snapshot: FundedPriceSnapshot } | null>(null);
  const snapshot = loaded?.api === api && loaded.listingId === listingId ? loaded.snapshot : null;
  const [value, setValue] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);
  const saving = useRef<number | null>(null);
  const writeSeq = useRef(0);
  const currentContext = useRef({ api, listingId });
  currentContext.current = { api, listingId };
  const isCurrent = () => currentContext.current.api === api && currentContext.current.listingId === listingId;

  useEffect(() => {
    setLoaded(null);
    setValue("");
    setError(null);
    setNotice(null);
    setLoading(true);
    const controller = new AbortController();
    request.current = controller;
    void (async () => {
      await pendingWrites.get(listingId);
      if (controller.signal.aborted || !isCurrent()) return;
      try {
        const result = await api.readFundedPrice(listingId, controller.signal);
        if (!controller.signal.aborted && isCurrent()) {
          setLoaded({ api, listingId, snapshot: result });
          setValue(result.price_per_gpu_second_base_units ?? "");
        }
      } catch (failure) {
        if (!controller.signal.aborted && isCurrent()) setError(failure instanceof Error ? failure.message : "Giá thanh toán chưa khả dụng.");
      } finally {
        if (!controller.signal.aborted && isCurrent()) setLoading(false);
      }
    })();
    return () => {
      controller.abort();
    };
  }, [api, listingId]);

  async function refresh(): Promise<boolean> {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoaded(null);
    setError(null);
    setNotice(null);
    setLoading(true);
    try {
      const latest = await api.readFundedPrice(listingId, controller.signal);
      if (!controller.signal.aborted && isCurrent()) {
        setLoaded({ api, listingId, snapshot: latest });
        setValue(latest.price_per_gpu_second_base_units ?? "");
      }
      return !controller.signal.aborted && isCurrent();
    } catch (failure) {
      if (!controller.signal.aborted && isCurrent()) {
        setError(failure instanceof Error ? failure.message : "Giá thanh toán chưa khả dụng.");
      }
      return false;
    } finally {
      if (!controller.signal.aborted && isCurrent()) setLoading(false);
    }
  }

  async function write(price: string | null) {
    if (!snapshot || saving.current !== null || loading || pendingWrites.has(listingId)) return;
    if (price !== null && !validPrice(price)) {
      setError("Nhập số nguyên dương dạng chuẩn theo đơn vị cơ sở (tối đa uint256).");
      return;
    }
    const release = acquireMutation();
    if (!release) return;
    const generation = ++writeSeq.current;
    saving.current = generation;
    let settle!: () => void;
    const settled = new Promise<void>(resolve => { settle = resolve; });
    pendingWrites.set(listingId, settled);
    setBusy(true);
    setError(null);
    setNotice(null);
    const controller = new AbortController();
    request.current = controller;
    try {
      const updated = await api.setFundedPrice(listingId, snapshot.listing_version, price, controller.signal);
      if (!controller.signal.aborted && isCurrent()) {
        setLoaded({ api, listingId, snapshot: updated });
        setValue(updated.price_per_gpu_second_base_units ?? "");
        setNotice("Đã tải lại giá thanh toán đã lưu. Điều này không xác nhận nhà cung cấp sẵn sàng hay có báo giá.");
      }
    } catch (failure) {
      if (controller.signal.aborted || !isCurrent()) return;
      const ambiguous = failure instanceof ListingsApiError
        && (failure.status === 0 || failure.status >= 500 || failure.code === "INVALID_RESPONSE");
      if (failure instanceof ListingsApiError && (failure.code === "STALE_LISTING_VERSION" || ambiguous)) {
        const reloaded = await refresh();
        if (isCurrent()) setError(reloaded
          ? ambiguous
            ? "Chưa rõ kết quả ghi. Đã tải lại giá trị đang lưu; hãy xem lại rồi chỉnh sửa lần nữa."
            : "Listing đã thay đổi. Đã tải lại giá trị đang lưu; hãy xem lại rồi chỉnh sửa lần nữa."
          : "Không xác nhận được kết quả ghi. Hãy tải lại giá đã lưu trước khi chỉnh sửa lần nữa.");
      } else {
        setError(failure instanceof Error ? failure.message : "Không cập nhật được giá thanh toán.");
      }
    } finally {
      if (saving.current === generation) {
        saving.current = null;
        setBusy(false);
      }
      if (pendingWrites.get(listingId) === settled) pendingWrites.delete(listingId);
      settle();
      release();
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void write(value);
  }

  return <section className="fx-surface listings-panel" aria-label="Chỉnh sửa giá thanh toán">
    <SectionHeading icon="wallet" title="Giá thanh toán" />
    <p>Giá lưu theo đơn vị cơ sở cho mỗi GPU giây. Có giá không có nghĩa nhà cung cấp đã sẵn sàng nhận Job có thanh toán.</p>
    {loading && <p role="status">Đang tải giá thanh toán đã lưu…</p>}
    {snapshot && <p>Phiên bản Listing: {snapshot.listing_version} · Phiên bản giá: {snapshot.price_version}</p>}
    {error && <p role="alert" className="listings-error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {snapshot && <form onSubmit={submit}>
      <label>Giá mỗi GPU giây (đơn vị cơ sở)
        <input inputMode="numeric" autoComplete="off" value={value} disabled={busy || sharedBusy || loading}
          onChange={event => setValue(event.target.value)} placeholder="Chưa cấu hình" />
      </label>
      <div className="listings-form-actions">
        <button type="submit" className="fx-button fx-button--primary" disabled={busy || sharedBusy || loading}>{busy ? "Đang lưu…" : "Đặt giá"}</button>
        <button type="button" className="fx-button" disabled={busy || sharedBusy || loading || snapshot.price_per_gpu_second_base_units === null}
          onClick={() => { void write(null); }}>Xóa giá</button>
      </div>
    </form>}
    <div className="listings-form-actions">
      <button type="button" className="fx-button" disabled={busy || sharedBusy || loading} onClick={() => { void refresh(); }}>Tải lại giá đã lưu</button>
      <button type="button" className="fx-button" disabled={busy || sharedBusy} onClick={onClose}>Đóng</button>
    </div>
  </section>;
}
