import { readFile, writeFile } from "node:fs/promises";
import { validateTelemetryContract, validateTelemetrySamples } from "./telemetry.mjs";

function arg(name) {
  const prefix = `--${name}=`;
  return process.argv.slice(2).find((value) => value.startsWith(prefix))?.slice(prefix.length);
}

const contractPath = arg("contract");
const outputPath = arg("output");
const startMs = Number(arg("plateau-start-ms"));
const endMs = Number(arg("plateau-end-ms"));
const base = process.env.PERF736_PROMETHEUS_URL;
if (!contractPath || !outputPath || !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs || !base) {
  process.stderr.write("usage: PERF736_PROMETHEUS_URL=... node collect-telemetry.mjs --contract=<approved-contract.json> --output=<jsonl> --plateau-start-ms=<epoch-ms> --plateau-end-ms=<epoch-ms>\n");
  process.exit(2);
}
const contract = validateTelemetryContract(JSON.parse(await readFile(contractPath, "utf8")));
const samples = [];
const startSeconds = Math.ceil(startMs / 1000);
const endSeconds = Math.floor((endMs - 1) / 1000);
for (const [metric, query] of Object.entries(contract.queries)) {
  const url = new URL("/api/v1/query_range", base);
  url.search = new URLSearchParams({ query, start: String(startSeconds), end: String(endSeconds), step: "1" });
  const headers = {};
  if (process.env.PERF736_PROMETHEUS_BEARER) headers.Authorization = `Bearer ${process.env.PERF736_PROMETHEUS_BEARER}`;
  const response = await fetch(url, { headers });
  if (!response.ok) throw new Error(`telemetry query failed (${response.status}) for ${metric}`);
  const body = await response.json();
  if (body.status !== "success" || body.data?.resultType !== "matrix" || body.data.result?.length !== 1) {
    throw new Error(`telemetry query did not return exactly one time series for ${metric}`);
  }
  for (const [seconds, raw] of body.data.result[0].values) {
    const timestampSeconds = Number(seconds);
    const value = Number(raw);
    if (!Number.isSafeInteger(timestampSeconds) || !Number.isFinite(value)) throw new Error(`telemetry query returned an invalid timestamp or value for ${metric}`);
    samples.push({ metric, timestamp_ms: timestampSeconds * 1000, value });
  }
}
validateTelemetrySamples(samples, { startMs, endMs, expectedStepMs: 1000 });
const raw = samples.map((sample) => JSON.stringify(sample)).join("\n") + "\n";
await writeFile(outputPath, raw, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: "perf736.telemetry-evidence.v1", source_revision: contract.source_revision, sample_count: samples.length, metric_counts: validateTelemetrySamples(samples, { startMs, endMs, expectedStepMs: 1000 }), output: outputPath })}\n`);
