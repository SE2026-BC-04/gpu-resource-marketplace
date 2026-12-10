import { readFile, writeFile } from "node:fs/promises";
import { ACTIONS, PROFILE } from "./profile.mjs";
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
    if (!Number.isFinite(time) || !Number.isFinite(value)) throw new TypeError("k6 point has an invalid timestamp or value");
    points.push({ metric: record.metric, timestamp_ms: time, value, tags: record.data.tags || {} });
  }
  return points;
}

function sumMetric(points, name) {
  return points.filter((point) => point.metric === name).reduce((sum, point) => sum + point.value, 0);
}

function validateTimestampedPlateau(points, startMs, endMs) {
  const plateau = points.filter((point) => point.tags?.phase === "plateau");
  if (plateau.some((point) => !Number.isFinite(point.timestamp_ms))) return { valid: false, reason: "timestamped plateau samples are missing" };
  if (plateau.some((point) => point.timestamp_ms < startMs || point.timestamp_ms >= endMs)) throw new TypeError("k6 sample is outside plateau window");
  return { valid: true };
}

function validateAcceptanceEvidence({ plateau, startMs, endMs, serverEvidence, cohortEvidence }) {
  const reasons = [];
  if (endMs - startMs !== 600000) reasons.push("exact 600-second window required");
  const responsePoints = plateau.filter((point) => point.metric === "perf736_all_responses");
  const requestIds = responsePoints.map((point) => point.tags?.request_id);
  if (!requestIds.length || requestIds.some((id) => typeof id !== "string" || !id) || new Set(requestIds).size !== requestIds.length) {
    reasons.push("request-linked k6 correlation IDs are missing or non-unique");
  }
  if (!serverEvidence || serverEvidence.schema !== "perf736.server-timing.v1") {
    reasons.push("server-linked timing evidence is missing");
  } else {
    const rows = serverEvidence.samples;
    const validWindow = serverEvidence.start_ms === startMs && serverEvidence.end_ms === endMs;
    const validRows = Array.isArray(rows) && rows.length > 0 && rows.every((row) =>
      typeof row.request_id === "string" && row.request_id && Number.isFinite(row.timestamp_ms) &&
      row.timestamp_ms >= startMs && row.timestamp_ms < endMs && Number.isFinite(row.duration_ms) && row.duration_ms >= 0 && Number.isInteger(row.status) && row.status >= 100 && row.status <= 599 &&
      ["read", "submit", "write"].includes(row.operation));
    const rowIds = validRows ? rows.map((row) => row.request_id) : [];
    const byId = new Map(validRows ? rows.map((row) => [row.request_id, row]) : []);
    const operationKinds = new Map(Object.values(ACTIONS).flat().map((action) => [action.id, action.kind]));
    const linked = requestIds.length > 0 && rowIds.length === requestIds.length &&
      byId.size === rowIds.length && responsePoints.every((point) => {
        const row = byId.get(point.tags?.request_id);
        return row && operationKinds.get(point.tags?.operation) === row.operation;
      });
    if (!validWindow || !validRows || !linked) reasons.push("server timing evidence is not exact-window and request-linked");
  }
  if (!cohortEvidence || cohortEvidence.schema !== "perf736.role-cohort.v1") {
    reasons.push("per-second role cohort evidence is missing");
  } else {
    const rows = cohortEvidence.samples;
    const firstSampleMs = Math.ceil(startMs / 1000) * 1000;
    const valid = cohortEvidence.start_ms === startMs && cohortEvidence.end_ms === endMs && Array.isArray(rows) &&
      rows.length === 600 && rows.every((row, index) => row.timestamp_ms === firstSampleMs + index * 1000 &&
        row.CLIENT === PROFILE.roles.CLIENT && row.WORKER === PROFILE.roles.WORKER && row.ADMIN === PROFILE.roles.ADMIN);
    if (!valid) reasons.push("per-second role cohort evidence does not cover the exact approved cohort/window");
  }
  return reasons;
}

export function analyzeRun({ k6Points, telemetrySamples, startMs, endMs, serverEvidence = null, cohortEvidence = null, sourceRevision = null }) {
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) throw new TypeError("valid plateau window is required");
  validateTelemetrySamples(telemetrySamples, { startMs, endMs, expectedStepMs: 1000 });
  const timestampValidation = validateTimestampedPlateau(k6Points, startMs, endMs);
  const plateau = k6Points.filter((point) => point.tags?.phase === "plateau");
  const readSamples = plateau.filter((point) => point.metric === "perf736_read_latency_ms").map((point) => point.value);
  const submitSamples = plateau.filter((point) => point.metric === "perf736_submit_latency_ms").map((point) => point.value);
  const responses = sumMetric(plateau, "perf736_all_responses");
  const errors5xx = sumMetric(plateau, "perf736_unexpected_5xx");
  const errors4xx = sumMetric(plateau, "perf736_unexpected_4xx");
  const transportFailures = sumMetric(plateau, "perf736_transport_failures");
  const failedChecks = sumMetric(plateau, "perf736_failed_checks");
  const selectedActions = sumMetric(plateau, "perf736_selected_actions");
  const completedActions = sumMetric(plateau, "perf736_completed_actions");
  if (readSamples.length + submitSamples.length > responses) throw new TypeError("inconsistent request counts: read and submit samples exceed all responses");
  const loadCpu = telemetrySamples.filter((sample) => sample.metric === "load_host_cpu_percent").map((sample) => sample.value);
  const loadRss = telemetrySamples.filter((sample) => sample.metric === "load_host_rss_bytes").map((sample) => sample.value);
  const readP95 = nearestRank95(readSamples);
  const submitP95 = nearestRank95(submitSamples);
  const cpuP95 = nearestRank95(loadCpu);
  const memoryPeak = loadRss.length ? Math.max(...loadRss) : null;
  const errorFraction = responses ? errors5xx / responses : null;
  const blockingReasons = validateAcceptanceEvidence({ plateau, startMs, endMs, serverEvidence, cohortEvidence });
  if (!/^[0-9a-f]{40}$/.test(sourceRevision || "") || serverEvidence?.source_revision !== sourceRevision || cohortEvidence?.source_revision !== sourceRevision) blockingReasons.push("candidate, server and cohort source revisions must match");
  const validServerSamples = !blockingReasons.includes("candidate, server and cohort source revisions must match") && !blockingReasons.includes("server timing evidence is not exact-window and request-linked") && !blockingReasons.includes("server-linked timing evidence is missing") ? serverEvidence.samples : [];
  const serverReads = validServerSamples.filter((row) => row.operation === "read" && row.status >= 200 && row.status < 300).map((row) => row.duration_ms);
  const serverSubmits = validServerSamples.filter((row) => row.operation === "submit" && (row.status === 200 || row.status === 201)).map((row) => row.duration_ms);
  const serverReadP95 = nearestRank95(serverReads), serverSubmitP95 = nearestRank95(serverSubmits);
  const criteria = {
    read_sample_count: serverReads.length >= GENERATOR_LIMITS.minimum_successful_reads,
    read_p95: serverReadP95 !== null && serverReadP95 <= GENERATOR_LIMITS.read_p95_ms,
    submit_sample_count: serverSubmits.length >= GENERATOR_LIMITS.minimum_accepted_submits,
    submit_p95: serverSubmitP95 !== null && serverSubmitP95 <= GENERATOR_LIMITS.submit_p95_ms,
    unexpected_5xx: errorFraction !== null && errorFraction < GENERATOR_LIMITS.maximum_unexpected_5xx_fraction,
    no_unexpected_4xx: errors4xx === 0,
    no_transport_failures: transportFailures === 0,
    action_response_accounting: selectedActions > 0 && selectedActions === completedActions && completedActions === responses,
    no_failed_checks: failedChecks === 0,
    generator_cpu_headroom: cpuP95 !== null && cpuP95 <= GENERATOR_LIMITS.cpu_p95_percent,
    generator_memory_headroom: memoryPeak !== null && memoryPeak <= GENERATOR_LIMITS.memory_peak_bytes,
  };
  const successfulReadIds = new Set(validServerSamples.filter((row) => row.operation === "read" && row.status >= 200 && row.status < 300).map((row) => row.request_id));
  const coveredReads = new Set(plateau.filter((point) => point.metric === "perf736_all_responses" && successfulReadIds.has(point.tags?.request_id)).map((point) => point.tags?.operation));
  const requiredReads = Object.values(ACTIONS).flat().filter((action) => action.kind === "read").map((action) => action.id);
  if (requiredReads.some((action) => !coveredReads.has(action))) blockingReasons.push("successful server evidence does not cover every required read action");
  if (!timestampValidation.valid) blockingReasons.push(timestampValidation.reason);
  const evidenceBlockers = blockingReasons.filter((reason) => reason !== "B9 integrated verification is required before PERF-736 acceptance");
  const profileCriteria = [
    "read_sample_count",
    "submit_sample_count",
    "no_unexpected_4xx",
    "no_transport_failures",
    "action_response_accounting",
    "no_failed_checks",
    "generator_cpu_headroom",
    "generator_memory_headroom",
  ];
  const failedProfileCriteria = profileCriteria.filter((name) => criteria[name] !== true);
  for (const name of failedProfileCriteria) blockingReasons.push(`profile validity criterion failed: ${name.replaceAll("_", " ")}`);

  const targetCriteria = ["read_p95", "submit_p95", "unexpected_5xx"];
  const failedTargetCriteria = targetCriteria.filter((name) => criteria[name] !== true);
  for (const name of failedTargetCriteria) blockingReasons.push(`accepted SUT target failed: ${name.replaceAll("_", " ")}`);

  blockingReasons.push("B9 integrated verification is required before PERF-736 acceptance");
  const verdict = evidenceBlockers.length || failedProfileCriteria.length
    ? "BLOCKED"
    : failedTargetCriteria.length
      ? "FAIL"
      : "BLOCKED";
  return Object.freeze({
    schema: "perf736.run-analysis.v1",
    verdict,
    analysis_scope: "valid-run SUT target misses are FAIL; profile validity and B9 evidence remain BLOCKED",
    blocking_reasons: Object.freeze(blockingReasons),
    plateau: Object.freeze({ start_ms: startMs, end_ms: endMs, duration_seconds: (endMs - startMs) / 1000 }),
    observations: Object.freeze({
      server_successful_read_samples: serverReads.length,
      server_accepted_submit_samples: serverSubmits.length,
      server_read_p95_nearest_rank_ms: serverReadP95,
      server_submit_p95_nearest_rank_ms: serverSubmitP95,
      successful_read_samples: readSamples.length,
      read_p95_nearest_rank_ms: readP95,
      accepted_submit_samples: submitSamples.length,
      submit_p95_nearest_rank_ms: submitP95,
      completed_responses: responses,
      throughput_responses_per_second: responses / ((endMs - startMs) / 1000),
      unexpected_5xx_count: errors5xx,
      unexpected_5xx_fraction: errorFraction,
      unexpected_4xx_count: errors4xx,
      transport_failure_count: transportFailures,
      selected_action_count: selectedActions,
      completed_action_count: completedActions,
      dropped_action_count: Math.max(0, selectedActions - completedActions),
      failed_check_count: failedChecks,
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
  const serverPath = arg("server-evidence");
  const cohortPath = arg("cohort-evidence");
  const sourceRevision = arg("source-revision");
  if (!rawPath || !telemetryPath || !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs || !outputPath) {
    process.stderr.write("usage: node analyze-run.mjs --k6-raw=<k6-raw.json> --telemetry=<telemetry.jsonl> --plateau-start-ms=<epoch-ms> --plateau-end-ms=<epoch-ms> --output=<new-report.json>\n");
    process.exit(2);
  }
  const [raw, telemetry] = await Promise.all([readFile(rawPath, "utf8"), readFile(telemetryPath, "utf8")]);
  const [serverEvidence, cohortEvidence] = await Promise.all([
    serverPath ? readFile(serverPath, "utf8").then(JSON.parse) : null,
    cohortPath ? readFile(cohortPath, "utf8").then(JSON.parse) : null,
  ]);
  const analysis = analyzeRun({ k6Points: readK6Points(raw.split(/\r?\n/)), telemetrySamples: telemetry.split(/\r?\n/).filter(Boolean).map(JSON.parse), startMs, endMs, serverEvidence, cohortEvidence, sourceRevision });
  await writeFile(outputPath, `${JSON.stringify(analysis, null, 2)}\n`, { flag: "wx", mode: 0o600 });
  process.stdout.write(`${JSON.stringify({ schema: analysis.schema, verdict: analysis.verdict, observations: analysis.observations, output: outputPath })}\n`);
  if (analysis.verdict === "FAIL") process.exitCode = 1;
  else if (analysis.verdict === "BLOCKED") process.exitCode = 2;
}
