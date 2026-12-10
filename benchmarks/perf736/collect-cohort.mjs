import { readFile, writeFile } from "node:fs/promises";
import { buildCohortEvidence, COHORT_ROLES } from "./cohort.mjs";

const arg = (name) => process.argv.slice(2).find((value) => value.startsWith(`--${name}=`))?.slice(name.length + 3);
const contractPath = arg("contract"), output = arg("output");
const start = Number(arg("plateau-start-ms")), end = Number(arg("plateau-end-ms"));
const base = process.env.PERF736_PROMETHEUS_URL;
if (!contractPath || !output || !base || !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || end <= start || (end - start) % 1000 !== 0) throw new TypeError("explicit contract, whole-second-duration window, Prometheus URL and output required");
const contract = JSON.parse(await readFile(contractPath, "utf8"));
if (contract.schema !== "perf736.cohort-contract.v1" || !/^[0-9a-f]{40}$/.test(contract.source_revision || "") || COHORT_ROLES.some((role) => typeof contract.queries?.[role] !== "string" || !contract.queries[role].trim())) throw new TypeError("explicit source-pinned per-role cohort queries required");
const samples = [];
for (const role of COHORT_ROLES) {
  const url = new URL("/api/v1/query_range", base);
  url.search = new URLSearchParams({ query: contract.queries[role], start: String(Math.ceil(start / 1000)), end: String(Math.floor((end - 1) / 1000)), step: "1" });
  const headers = {};
  if (process.env.PERF736_PROMETHEUS_BEARER) headers.Authorization = `Bearer ${process.env.PERF736_PROMETHEUS_BEARER}`;
  const response = await fetch(url, { headers });
  if (!response.ok) throw new Error(`cohort query failed for ${role}: ${response.status}`);
  const body = await response.json();
  if (body.status !== "success" || body.data?.resultType !== "matrix" || body.data.result?.length !== 1 || !Array.isArray(body.data.result[0].values)) throw new Error(`cohort query must return one series for ${role}`);
  for (const [seconds, value] of body.data.result[0].values) {
    const timestampSeconds = Number(seconds);
    if (!Number.isSafeInteger(timestampSeconds)) throw new Error(`cohort query returned an invalid timestamp for ${role}`);
    samples.push({ role, timestamp_ms: timestampSeconds * 1000, value: Number(value) });
  }
}
const evidence = { ...buildCohortEvidence(samples, start, end), source_revision: contract.source_revision };
await writeFile(output, `${JSON.stringify(evidence)}\n`, { flag: "wx", mode: 0o600 });
process.stdout.write(`${JSON.stringify({ schema: evidence.schema, source_revision: evidence.source_revision, sample_count: evidence.samples.length, output })}\n`);
