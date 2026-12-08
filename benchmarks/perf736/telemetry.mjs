export const REQUIRED_TELEMETRY = Object.freeze([
  "load_host_cpu_percent",
  "load_host_rss_bytes",
  "sut_cpu_percent",
  "sut_rss_bytes",
  "postgres_pool_wait_seconds",
  "postgres_pool_checked_out",
  "manager_queue_depth",
  "manager_oldest_due_age_seconds",
  "deadline_progress_total",
]);

export function validateTelemetryContract(contract) {
  if (!contract || contract.schema !== "perf736.telemetry-contract.v1") throw new TypeError("unsupported telemetry contract");
  const missing = REQUIRED_TELEMETRY.filter((name) => typeof contract.queries?.[name] !== "string" || !contract.queries[name].trim());
  if (missing.length) throw new TypeError(`telemetry query mappings missing: ${missing.join(",")}`);
  if (!/^[0-9a-f]{40}$/.test(contract.source_revision || "")) throw new TypeError("telemetry contract must pin the source revision");
  return contract;
}

export function validateTelemetrySamples(samples, { startMs, endMs, expectedStepMs = 1000 }) {
  if (!Array.isArray(samples) || samples.length === 0) throw new TypeError("telemetry samples are required");
  const seen = new Map(REQUIRED_TELEMETRY.map((name) => [name, []]));
  for (const sample of samples) {
    if (!seen.has(sample.metric) || !Number.isFinite(sample.timestamp_ms) || !Number.isFinite(sample.value)) {
      throw new TypeError("telemetry sample has an unsupported metric or invalid number");
    }
    if (sample.timestamp_ms < startMs || sample.timestamp_ms >= endMs) throw new TypeError("telemetry sample is outside plateau window");
    seen.get(sample.metric).push(sample.timestamp_ms);
  }
  for (const [metric, timestamps] of seen) {
    if (timestamps.length < 2) throw new TypeError(`telemetry metric has insufficient samples: ${metric}`);
    timestamps.sort((a, b) => a - b);
    if (timestamps[0] > startMs + expectedStepMs || timestamps.at(-1) < endMs - expectedStepMs) {
      throw new TypeError(`telemetry metric does not cover the requested window: ${metric}`);
    }
    for (let i = 1; i < timestamps.length; i += 1) {
      if (timestamps[i] - timestamps[i - 1] > expectedStepMs * 2) throw new TypeError(`telemetry gap exceeds contract: ${metric}`);
    }
  }
  return Object.freeze(Object.fromEntries([...seen].map(([metric, values]) => [metric, values.length])));
}
