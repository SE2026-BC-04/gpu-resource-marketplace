export const COHORT_ROLES = Object.freeze(["CLIENT", "WORKER", "ADMIN"]);

export function buildCohortEvidence(samples, startMs, endMs) {
  if (!Number.isSafeInteger(startMs) || !Number.isSafeInteger(endMs) || endMs <= startMs || (endMs - startMs) % 1000 !== 0 || !Array.isArray(samples)) throw new TypeError("invalid cohort window or samples");
  const count = (endMs - startMs) / 1000;
  const firstSampleMs = Math.ceil(startMs / 1000) * 1000;
  const rows = Array.from({ length: count }, (_, index) => ({ timestamp_ms: firstSampleMs + index * 1000 }));
  for (const sample of samples) {
    const offset = (sample.timestamp_ms - firstSampleMs) / 1000;
    if (!COHORT_ROLES.includes(sample.role) || !Number.isSafeInteger(sample.timestamp_ms) || !Number.isInteger(offset) || offset < 0 || offset >= count || !Number.isSafeInteger(sample.value) || sample.value < 0 || Object.hasOwn(rows[offset], sample.role)) throw new TypeError("invalid or duplicate cohort sample");
    rows[offset][sample.role] = sample.value;
  }
  if (rows.some((row) => COHORT_ROLES.some((role) => !Object.hasOwn(row, role)))) throw new TypeError("missing cohort sample");
  return { schema: "perf736.role-cohort.v1", start_ms: startMs, end_ms: endMs, samples: rows };
}
