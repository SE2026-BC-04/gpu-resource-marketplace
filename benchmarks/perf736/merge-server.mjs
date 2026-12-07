import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

export function mergeServerEvidence(streams) {
  if (!Array.isArray(streams) || streams.length !== 2) throw new TypeError("exactly two API streams are required");
  const [first, second] = streams;
  if (streams.some((s) => s?.schema !== "perf736.server-timing.v1" || !Number.isSafeInteger(s.start_ms) || !Number.isSafeInteger(s.end_ms) || s.end_ms <= s.start_ms || !Array.isArray(s.samples)) || first.start_ms !== second.start_ms || first.end_ms !== second.end_ms) throw new TypeError("server evidence window mismatch");
  if (streams.some((s) => !/^[0-9a-f]{40}$/.test(s.source_revision || "")) || first.source_revision !== second.source_revision) throw new TypeError("server source revision mismatch");
  if (streams.some((s) => typeof s.api_unit !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(s.api_unit)) || first.api_unit === second.api_unit) throw new TypeError("distinct API unit identities required");
  const seen = new Set();
  const samples = streams.flatMap((stream) => stream.samples);
  for (const sample of samples) {
    if (typeof sample.request_id !== "string" || !sample.request_id || seen.has(sample.request_id)) throw new TypeError("missing or duplicate server request identity");
    if (!Number.isFinite(sample.timestamp_ms) || sample.timestamp_ms < first.start_ms || sample.timestamp_ms >= first.end_ms || !Number.isFinite(sample.duration_ms) || sample.duration_ms < 0 || !Number.isInteger(sample.status) || sample.status < 100 || sample.status > 599 || !["read", "submit", "write"].includes(sample.operation)) throw new TypeError("invalid server sample");
    seen.add(sample.request_id);
  }
  return { schema: first.schema, start_ms: first.start_ms, end_ms: first.end_ms, source_revision: first.source_revision, api_units: [first.api_unit, second.api_unit], samples };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const inputs = process.argv.slice(2).filter((arg) => arg.startsWith("--input=")).map((arg) => arg.slice(8));
  const output = process.argv.slice(2).find((arg) => arg.startsWith("--output="))?.slice(9);
  if (inputs.length !== 2 || !output || inputs[0] === inputs[1]) throw new TypeError("two distinct --input files and --output are required");
  const streams = await Promise.all(inputs.map((path) => readFile(path, "utf8").then(JSON.parse)));
  await writeFile(output, `${JSON.stringify(mergeServerEvidence(streams))}\n`, { flag: "wx", mode: 0o600 });
}
