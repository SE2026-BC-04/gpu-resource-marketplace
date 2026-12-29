import { afterEach, describe, expect, it } from "vitest";

import { getLocalJobName, setLocalJobName } from "./localJobLabels";

const JOB_ID = "33333333-3333-4333-8333-333333333333";

afterEach(() => {
  localStorage.clear();
});

describe("local demo Job labels", () => {
  it("trims and reads a label by Job ID", () => {
    setLocalJobName(JOB_ID, "  Huấn luyện A100  ");

    expect(getLocalJobName(JOB_ID)).toBe("Huấn luyện A100");
  });

  it("limits the stored label to 80 Unicode characters", () => {
    setLocalJobName(JOB_ID, "GPU 🚀".repeat(20));

    expect(Array.from(getLocalJobName(JOB_ID) ?? "")).toHaveLength(80);
  });

  it("ignores malformed Job IDs and blank labels", () => {
    setLocalJobName("not-a-job-id", "Do not store");
    setLocalJobName(JOB_ID, "   ");

    expect(getLocalJobName("not-a-job-id")).toBeNull();
    expect(getLocalJobName(JOB_ID)).toBeNull();
    expect(localStorage.length).toBe(0);
  });
});
