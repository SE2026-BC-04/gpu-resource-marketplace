import { describe, expect, it, vi } from "vitest";

import type { JobResponse } from "../../api/jobs";
import { downloadJobHistoryCsv, serializeJobHistoryCsv } from "./jobHistoryExport";

function job(overrides: Partial<JobResponse> = {}): JobResponse {
  return {
    id: "33333333-3333-4333-8333-333333333341",
    listing_id: "11111111-1111-4111-8111-111111111111",
    gpu_count: 2,
    duration_seconds: 60,
    status: "FAILED",
    failure_reason: "WORKER_FAULT",
    submitted_at: "2026-12-01T10:00:00.000000Z",
    started_at: "2026-12-01T10:01:00.000000Z",
    terminal_at: "2026-12-01T10:03:00.000000Z",
    ...overrides,
  };
}

describe("Job history CSV export", () => {
  it("serializes only the public Job history fields with CRLF rows", () => {
    expect(serializeJobHistoryCsv([job()])).toBe([
      "Job ID,Listing ID,Status,Failure reason,GPU count,Duration (seconds),Submitted at,Started at,Terminal at",
      "33333333-3333-4333-8333-333333333341,11111111-1111-4111-8111-111111111111,FAILED,WORKER_FAULT,2,60,2026-12-01T10:00:00.000000Z,2026-12-01T10:01:00.000000Z,2026-12-01T10:03:00.000000Z",
      "",
    ].join("\r\n"));
  });

  it("leaves nullable lifecycle values empty and quotes CSV delimiters safely", () => {
    const unusual = job({
      id: '33333333-3333-4333-8333-333333333341,"quoted"\nline' as JobResponse["id"],
      started_at: null,
      terminal_at: null,
    });
    expect(serializeJobHistoryCsv([unusual])).toContain('"33333333-3333-4333-8333-333333333341,""quoted""\nline"');
    expect(serializeJobHistoryCsv([unusual]).split("\r\n")[1].endsWith(",," )).toBe(true);
  });

  it("downloads a UTF-8 CSV blob and releases its temporary object URL", async () => {
    const createDescriptor = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
    const revokeDescriptor = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    const createObjectURL = vi.fn((_blob: Blob) => "blob:job-history");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    try {
      downloadJobHistoryCsv([job()]);

      expect(createObjectURL).toHaveBeenCalledOnce();
      const blob = createObjectURL.mock.calls[0][0];
      expect(blob.type).toBe("text/csv;charset=utf-8");
      const contents = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsText(blob);
      });
      expect(contents).toContain("Job ID,Listing ID,Status");
      expect(click).toHaveBeenCalledOnce();
      expect(revokeObjectURL).toHaveBeenCalledWith("blob:job-history");
    } finally {
      click.mockRestore();
      if (createDescriptor) Object.defineProperty(URL, "createObjectURL", createDescriptor);
      else Reflect.deleteProperty(URL, "createObjectURL");
      if (revokeDescriptor) Object.defineProperty(URL, "revokeObjectURL", revokeDescriptor);
      else Reflect.deleteProperty(URL, "revokeObjectURL");
    }
  });
  it.each(["=1+1", "+1/1/2026", "-1+1", "@SUM(A1:A2)"])(
    "neutralizes spreadsheet formula prefix %s in exported text cells",
    (value) => {
      // The Jobs API timestamp parser currently accepts this legacy date expression.
      const csv = serializeJobHistoryCsv([job({ submitted_at: value })]);
      const submittedAt = csv.split("\r\n")[1].split(",")[6];
      expect(submittedAt).toBe("'" + value);
    },
  );

  it("neutralizes formulas after leading whitespace or control characters", () => {
    const value = "\t=1+1";
    const csv = serializeJobHistoryCsv([job({ submitted_at: value })]);
    const submittedAt = csv.split("\r\n")[1].split(",")[6];
    expect(submittedAt).toBe("'" + value);
  });
});