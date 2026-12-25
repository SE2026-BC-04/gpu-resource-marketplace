const dateTime = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "medium" });
const integer = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

/** Browser-local display of an API timestamp; keep the raw value in <time dateTime>. */
export function formatDateTime(value: string): string {
  return dateTime.format(new Date(value));
}

export function formatCount(value: number): string {
  return integer.format(value);
}

/** The API sends a ratio with four decimals ("0.8750"), so two decimals of a percentage are exact. */
export function formatSuccessRate(rate: string | null): string {
  return rate === null ? "Chưa có đánh giá" : `${(Number(rate) * 100).toFixed(2).replace(".", ",")}%`;
}
