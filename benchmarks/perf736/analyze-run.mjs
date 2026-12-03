import { readFile, writeFile } from "node:fs/promises";
import { validateTelemetrySamples } from "./telemetry.mjs";

export const GENERATOR_LIMITS = Object.freeze({
  cpu_p95_percent: 80,
  memory_peak_bytes: 0.85 * 8 * 1024 ** 3,
  minimum_successful_reads: 1000,
  minimum_accepted_submits: 500,
  read_p95_ms: 2000,
  submit_p95_ms: 3000,
  maximum_unexpected_5xx_fraction: 0.01,
});

function nearestRank95(values) {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.ceil(0.95 * sorted.length) - 1];
}

function readK6Points(lines) {
  const points = [];
  for (const line of lines) {
    if (!line.trim()) continue;
    const record = JSON.parse(line);
    if (record.type !== "Point" || !record.metric || !record.data) continue;
    const time = Date.parse(record.data.time);
    const value = Number(record.data.value);
    if (!Number.isFinite(time) || !Number.isFinite(value)) continue;
    points.push({ metric: record.metric, timestamp_ms: time, value, tags: record.data.tags || {} });
  }
  return points;
}

export function analyzeRun({ k6Points, telemetrySamples, startMs, endMs }) {
  validateTelemetrySamples(telemetrySamples, { startMs, endMs, expectedStepMs: 1000 });
  const plateau = k6Points.filter((point) => point.tags?.phase === "plateau");
  const readSamples = plateau.filter((point) => point.metric === "perf736_read_latency_ms").map((point) => point.value);
  const submitSamples = plateau.filter((point) => point.metric === "perf736_submit_latency_ms").map((point) => point.value);
  const responses = plateau.filter((point) => point.metric === "perf736_all_responses").length;
  const errors5xx = plateau.filter((point) => point.metric === "perf736_unexpected_5xx" && point.value > 0).length;
  const dropped = plateau.filter((point) => point.metric === "perf736_dropped_actions" && point.value > 0).length;
  const loadCpu = telemetrySamples.filter((sample) => sample.metric === "load_host_cpu_percent").map((sample) => sample.value);
  const loadRss = telemetrySamples.filter((sample) => sample.metric === "load_host_rss_bytes").map((sample) => sample.value);
  const readP95 = nearestRank95(readSamples);
  const submitP95 = nearestRank95(submitSamples);
  const cpuP95 = nearestRank95(loadCpu);
  const memoryPeak = loadRss.length ? Math.max(...loadRss) : null;
  const errorFraction = responses ? errors5xx / responses : null;
  const criteria = {
    read_sample_count: readSamples.length >= GENERATOR_LIMITS.minimum_successful_reads,
    read_p95: readP95 !== null && readP95 <= GENERATOR_LIMITS.read_p95_ms,
    submit_sample_count: submitSamples.length >= GENERATOR_LIMITS.minimum_accepted_submits,
    submit_p95: submitP95 !== null && submitP95 <= GENERATOR_LIMITS.submit_p95_ms,
    unexpected_5xx: errorFraction !== null && errorFraction < GENERATOR_LIMITS.maximum_unexpected_5xx_fraction,
    no_dropped_actions: dropped === 0,
    generator_cpu_headroom: cpuP95 !== null && cpuP95 <= GENERATOR_LIMITS.cpu_p95_percent,
    generator_memory_headroom: memoryPeak !== null && memoryPeak <= GENERATOR_LIMITS.memory_peak_bytes,
  };
  return Object.freeze({
    schema: "perf736.run-analysis.v1",
    verdict: Object.values(criteria).every(Boolean) ? "PASS" : "FAIL",
    plateau: Object.freeze({ start_ms: startMs, end_ms: endMs, duration_seconds: (endMs - startMs) / 1000 }),
    observations: Object.freeze({
      successful_read_samples: readSamples.length,
      read_p95_nearest_rank_ms: readP95,
      accepted_submit_samples: submitSamples.length,
      submit_p95_nearest_rank_ms: submitP95,
      completed_responses: responses,
      throughput_responses_per_second: responses / ((endMs - startMs) / 1000),
      unexpected_5xx_count: errors5xx,
      unexpected_5xx_fraction: errorFraction,
      dropped_actions: dropped,
      load_host_cpu_p95_percent: cpuP95,
      load_host_rss_peak_bytes: memoryPeak,
    }),
    criteria: Object.freeze(criteria),
  });
}

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

if (process.argv[1]?.endsWith("analyze-run.mjs")) {
  const rawPath = arg("k6-raw");
  const telemetryPath = arg("telemetry");
  const startMs = Number(arg("plateau-start-ms"));
  const endMs = Number(arg("plateau-end-ms"));
  const outputPath = arg("output");
  if (!rawPath || !telemetryPath || !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs || !outputPath) {
    process.stderr.write("usage: node analyze-run.mjs --k6-raw=<k6-raw.json> --telemetry=<telemetry.jsonl> --plateau-start-ms=<epoch-ms> --plateau-end-ms=<epoch-ms> --output=<new-report.json>\n");
    process.exit(2);
  }
  const [raw, telemetry] = await Promise.all([readFile(rawPath, "utf8"), readFile(telemetryPath, "utf8")]);
  const analysis = analyzeRun({ k6Points: readK6Points(raw.split(/\r?\n/)), telemetrySamples: telemetry.split(/\r?\n/).filter(Boolean).map(JSON.parse), startMs, endMs });
  await writeFile(outputPath, `${JSON.stringify(analysis, null, 2)}\n`, { flag: "wx", mode: 0o600 });
  process.stdout.write(`${JSON.stringify({ schema: analysis.schema, verdict: analysis.verdict, observations: analysis.observations, output: outputPath })}\n`);
  if (analysis.verdict !== "PASS") process.exitCode = 1;
}
