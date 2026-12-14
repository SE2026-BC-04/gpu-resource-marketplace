import type { JobResponse } from "../../api/jobs";

const SPREADSHEET_FORMULA_PREFIX = /^[\x00-\x20\uFEFF]*[=+\-@]/;

const columns = [
  "Job ID",
  "Listing ID",
  "Status",
  "Failure reason",
  "GPU count",
  "Duration (seconds)",
  "Submitted at",
  "Started at",
  "Terminal at",
] as const;

function csvCell(value: string | number | null): string {
  const rawText = value === null ? "" : String(value);
  const text = SPREADSHEET_FORMULA_PREFIX.test(rawText) ? "'" + rawText : rawText;
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

export function serializeJobHistoryCsv(jobs: readonly JobResponse[]): string {
  const rows = jobs.map((job) => [
    job.id,
    job.listing_id,
    job.status,
    job.failure_reason,
    job.gpu_count,
    job.duration_seconds,
    job.submitted_at,
    job.started_at,
    job.terminal_at,
  ] as const);
  return [columns, ...rows]
    .map((row) => row.map(csvCell).join(","))
    .join("\r\n") + "\r\n";
}

export function downloadJobHistoryCsv(jobs: readonly JobResponse[]): void {
  const blob = new Blob([`\uFEFF${serializeJobHistoryCsv(jobs)}`], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "job-history.csv";
  link.hidden = true;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    URL.revokeObjectURL(url);
  }
}
