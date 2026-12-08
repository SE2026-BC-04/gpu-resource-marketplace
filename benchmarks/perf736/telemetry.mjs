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
  if (!Number.isSafeInteger(startMs) || !Number.isSafeInteger(endMs) || endMs <= startMs ||
      !Number.isSafeInteger(expectedStepMs) || expectedStepMs <= 0 || (endMs - startMs) % expectedStepMs !== 0) {
    throw new TypeError("telemetry window and sampling step must be explicit, positive, and evenly divisible");
  }
  if (!Array.isArray(samples) || samples.length === 0) throw new TypeError("telemetry samples are required");
  const seen = new Map(REQUIRED_TELEMETRY.map((name) => [name, []]));
  for (const sample of samples) {
    if (!seen.has(sample.metric) || !Number.isSafeInteger(sample.timestamp_ms) || !Number.isFinite(sample.value)) {
      throw new TypeError("telemetry sample has an unsupported metric or invalid number");
    }
    if (sample.timestamp_ms < startMs || sample.timestamp_ms >= endMs) throw new TypeError("telemetry sample is outside plateau window");
    seen.get(sample.metric).push(sample.timestamp_ms);
  }
  const firstSampleMs = Math.ceil(startMs / expectedStepMs) * expectedStepMs;
  const expectedTimestamps = Array.from(
    { length: (endMs - startMs) / expectedStepMs },
    (_, index) => firstSampleMs + index * expectedStepMs,
  );
  for (const [metric, timestamps] of seen) {
    if (timestamps.length !== expectedTimestamps.length) throw new TypeError(`telemetry gap or duplicate: ${metric}`);
    for (let i = 0; i < timestamps.length; i += 1) {
      if (timestamps[i] !== expectedTimestamps[i]) throw new TypeError(`telemetry grid gap or duplicate: ${metric}`);
    }
  }
  return Object.freeze(Object.fromEntries([...seen].map(([metric, values]) => [metric, values.length])));
}
