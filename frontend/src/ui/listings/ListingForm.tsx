import { useRef, useState } from "react";
import type { FormEvent } from "react";

import type { Listing, ListingInput } from "../../api/listings";

interface Props {
  listing?: Listing;
  busy: boolean;
  onSubmit: (input: ListingInput | Partial<ListingInput>) => Promise<void>;
  onCancel: () => void;
}

function positiveInteger(raw: string): number {
  if (!/^[0-9]+$/.test(raw) || !Number.isSafeInteger(Number(raw)) || Number(raw) < 1 || Number(raw) > 2147483647) {
    throw new Error("VRAM and total GPUs must be positive integers up to 2147483647.");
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
      if (!name || name.length > 160) throw new Error("GPU model must be 1 to 160 characters.");
      const amount = price.trim();
      if (amount && (!/^[0-9]+\.[0-9]{2}$/.test(amount) || amount.split(".")[0].replace(/^0+/, "").length > 10)) {
        throw new Error("Mock price must have two decimal places, from 0.00 to 9999999999.99.");
      }
      const values: ListingInput = { gpu_model: name, vram_gb: positiveInteger(vram), total_gpu_count: positiveInteger(total), mock_price_per_hour: amount || null };
      const input = listing ? Object.fromEntries(Object.entries(values).filter(([key, value]) => listing[key as keyof ListingInput] !== value)) : values;
      if (!Object.keys(input).length) throw new Error("No changes to save.");
      await onSubmit(input);
    } catch (failure) {
      if (!(failure instanceof Error && failure.name === "AbortError")) setError(failure instanceof Error ? failure.message : "Unable to save Listing.");
    } finally {
      submitting.current = false;
    }
  }

  return (
    <section className="listings-panel" aria-labelledby="listing-form-title">
      <h2 id="listing-form-title">{listing ? "Edit Listing" : "Create Listing"}</h2>
      <form onSubmit={submit} noValidate>
        <fieldset disabled={busy} className="listings-fields">
          <label>GPU model<input value={model} onChange={event => setModel(event.target.value)} maxLength={160} required /></label>
          <label>VRAM (GB)<input inputMode="numeric" value={vram} onChange={event => setVram(event.target.value)} required /></label>
          <label>Total GPUs<input inputMode="numeric" value={total} onChange={event => setTotal(event.target.value)} required /></label>
          <label>Mock price/hour (optional)<input inputMode="decimal" placeholder="12.50" value={price} onChange={event => setPrice(event.target.value)} /></label>
        </fieldset>
        {error && <p role="alert" className="listings-error">{error}</p>}
        <div className="listings-actions">
          <button type="submit" disabled={busy}>{busy ? "Saving…" : "Save Listing"}</button>
          <button type="button" disabled={busy} onClick={onCancel}>Cancel</button>
        </div>
      </form>
    </section>
  );
}
