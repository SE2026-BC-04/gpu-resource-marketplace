import { useRef, useState } from "react";
import type { FormEvent } from "react";

import type { Listing, ListingInput } from "../../api/listings";
import { EmptyState, Notice, SectionHeading, Surface } from "../design-system/components";

interface Props {
  listing?: Listing;
  busy: boolean;
  onSubmit: (input: ListingInput | Partial<ListingInput>) => Promise<void>;
  onCancel: () => void;
}

function positiveInteger(raw: string): number {
  if (!/^[0-9]+$/.test(raw) || !Number.isSafeInteger(Number(raw)) || Number(raw) < 1 || Number(raw) > 2147483647) {
    throw new Error("VRAM và tổng số GPU phải là số nguyên dương, tối đa 2147483647.");
  }
  return Number(raw);
}

export function ListingForm({ listing, busy, onSubmit, onCancel }: Props) {
  const [model, setModel] = useState(listing?.gpu_model ?? "");
  const [vram, setVram] = useState(String(listing?.vram_gb ?? ""));
  const [total, setTotal] = useState(String(listing?.total_gpu_count ?? ""));
  const [price, setPrice] = useState(listing?.mock_price_per_hour ?? "");
  const [error, setError] = useState<string | null>(null);
  const submitting = useRef(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || submitting.current) return;
    submitting.current = true;
    setError(null);
    try {
      const name = model.trim();
      if (!name || name.length > 160) throw new Error("Tên model GPU phải có từ 1 đến 160 ký tự.");
      const amount = price.trim();
      if (amount && (!/^[0-9]+\.[0-9]{2}$/.test(amount) || amount.split(".")[0].replace(/^0+/, "").length > 10)) {
        throw new Error("Giá mô phỏng phải có đúng hai chữ số thập phân, từ 0.00 đến 9999999999.99.");
      }
      const values: ListingInput = { gpu_model: name, vram_gb: positiveInteger(vram), total_gpu_count: positiveInteger(total), mock_price_per_hour: amount || null };
      const input = listing ? Object.fromEntries(Object.entries(values).filter(([key, value]) => listing[key as keyof ListingInput] !== value)) : values;
      if (!Object.keys(input).length) throw new Error("Không có thay đổi để lưu.");
      await onSubmit(input);
    } catch (failure) {
      if (!(failure instanceof Error && failure.name === "AbortError")) setError(failure instanceof Error ? failure.message : "Không lưu được Listing.");
    } finally {
      submitting.current = false;
    }
  }

  const filled = model.trim() !== "" && vram !== "" && total !== "";

  return (
    <section className="listings-editor" aria-labelledby="listing-form-title">
      <Surface>
        <SectionHeading icon="file" title={listing ? "Chỉnh sửa Listing" : "Tạo Listing GPU"} id="listing-form-title" />
        <form onSubmit={submit} noValidate>
          <fieldset disabled={busy} className="listings-fields">
            <label>Tên model GPU<input value={model} placeholder="Ví dụ: NVIDIA A100" onChange={event => setModel(event.target.value)} maxLength={160} required /></label>
            <label>VRAM (GB)<input inputMode="numeric" value={vram} placeholder="Ví dụ: 80" onChange={event => setVram(event.target.value)} required /></label>
            <label>Tổng số GPU<input inputMode="numeric" value={total} placeholder="Ví dụ: 4" onChange={event => setTotal(event.target.value)} required /></label>
            <label>Giá mô phỏng/giờ (tùy chọn)<input inputMode="decimal" placeholder="Ví dụ: 12.50" value={price} onChange={event => setPrice(event.target.value)} /></label>
          </fieldset>
          <p className="fx-hint">Giá mô phỏng chỉ để hiển thị, không phải số tiền thanh toán.</p>
          {error && <p role="alert" className="listings-error">{error}</p>}
          <div className="listings-form-actions">
            <button type="button" className="fx-button" disabled={busy} onClick={onCancel}>Hủy</button>
            <button type="submit" className="fx-button fx-button--primary" disabled={busy}>{busy ? "Đang lưu…" : "Lưu Listing"}</button>
          </div>
        </form>
      </Surface>
      <Surface aria-label="Tóm tắt Listing">
        <SectionHeading icon="chart" title="Tóm tắt Listing" />
        {filled
          ? <dl><dt>Model</dt><dd>{model.trim()}</dd><dt>VRAM</dt><dd>{vram} GB</dd><dt>Tổng số</dt><dd>{total} GPU</dd><dt>Giá mô phỏng</dt><dd>{price.trim() || "Không đặt"}</dd></dl>
          : <EmptyState icon="chip" title="Chưa đủ dữ liệu để xem tóm tắt"><p>Vui lòng điền tên model, VRAM và tổng số GPU.</p></EmptyState>}
        <Notice tone="brand">Listing chỉ được ghi nhận sau khi backend phản hồi thành công.</Notice>
      </Surface>
    </section>
  );
}
