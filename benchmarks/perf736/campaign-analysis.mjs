import { PROFILE } from "./profile.mjs";
import { K6_IMAGE, K6_VERSION } from "./campaign-plan.mjs";
import { evaluateOracleReport } from "./correctness-oracle.mjs";

const SHA256 = /^[0-9a-f]{64}$/;
const B9_ONLY_BLOCKER = "B9 integrated verification is required before PERF-736 acceptance";
const SCALING_LIMITS = Object.freeze({ read_p95_ratio: 1.5, submit_p95_ratio: 1.5, throughput_ratio: 0.85 });

function finiteNonNegative(value) {
  return Number.isFinite(value) && value >= 0;
}

function validatePlan(plan) {
  if (plan?.schema !== "perf736.campaign-plan.v1" || plan.profile !== PROFILE.id) throw new TypeError("campaign plan schema or profile is invalid");
  if (!/^[0-9a-f]{40}$/.test(plan.source_revision || "")) throw new TypeError("campaign plan must pin a source revision");
  if (!Number.isFinite(Date.parse(plan.fixture_epoch_utc || "")) || !plan.fixture_epoch_utc.endsWith("Z")) throw new TypeError("campaign plan fixture epoch is invalid");
  if (plan.tool?.name !== "k6" || plan.tool.version !== K6_VERSION || plan.tool.image !== K6_IMAGE) throw new TypeError("campaign plan does not use the pinned k6 image");
  const expected = ["SCA-1X", "SCA-5X"].flatMap((dataset) => [1, 2, 3].map((repetition) => `${dataset}:${repetition}`)).sort();
  const actual = Array.isArray(plan.runs) ? plan.runs.map((run) => `${run.dataset}:${run.repetition}`).sort() : [];
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) throw new TypeError("campaign plan must contain exactly the six approved runs");
}

function validateRun(run, plan) {
  if (!run || typeof run !== "object" || typeof run.run_id !== "string" || !run.run_id.trim()) throw new TypeError("each run needs a stable run_id");
  if (run.schema !== "perf736.run-provenance.v1" || run.execution_status !== "COMPLETED") throw new TypeError("run provenance is missing or the execution did not complete");
  if (![0, 99].includes(run.runner_exit_code)) throw new TypeError("completed run has an unrecognized k6 runner exit code");
  if (run.runner_exit_code === 99 && run.analysis?.verdict === "PASS") throw new TypeError("k6 threshold failure cannot be reported as a passing run");
  if (!plan.runs.some((planned) => planned.dataset === run.dataset && planned.repetition === run.repetition)) throw new TypeError("run is absent from the campaign plan");
  if (run.profile !== PROFILE.id || run.source_revision !== plan.source_revision || run.fixture_epoch_utc !== plan.fixture_epoch_utc) throw new TypeError("run profile, source revision, or fixture epoch differs from the plan");
  if (!/^[0-9a-f]{40}$/.test(run.source_tree || "")) throw new TypeError("run source tree must be pinned");
  for (const key of ["fixture_snapshot_sha256", "candidate_manifest_sha256", "host_manifest_sha256", "telemetry_contract_sha256", "sut_config_sha256"]) {
    if (!SHA256.test(run[key] || "")) throw new TypeError(`run ${key} must be a SHA-256 digest`);
  }
  if (run.k6_image !== plan.tool.image) throw new TypeError("run k6 image differs from the pinned campaign image");
  const analysis = run.analysis;
  if (analysis?.schema !== "perf736.run-analysis.v1" || !["PASS", "FAIL", "BLOCKED"].includes(analysis.verdict) || !Array.isArray(analysis.blocking_reasons)) {
    throw new TypeError("run analysis is missing or has an unrecognized verdict");
  }
  if ((analysis.verdict === "PASS" && analysis.blocking_reasons.length !== 0) || (analysis.verdict !== "PASS" && analysis.blocking_reasons.length === 0)) {
    throw new TypeError("run analysis verdict conflicts with its blocking reasons");
  }
  if (analysis.plateau?.duration_seconds !== PROFILE.plateauSeconds) throw new TypeError("run analysis does not cover the exact ADR-007 plateau");
  const observations = analysis.observations;
  for (const key of ["server_read_p95_nearest_rank_ms", "server_submit_p95_nearest_rank_ms", "throughput_responses_per_second"]) {
    if (!finiteNonNegative(observations?.[key])) throw new TypeError(`run analysis is missing a valid ${key}`);
  }
  const requiredCriteria = ["read_sample_count", "read_p95", "submit_sample_count", "submit_p95", "unexpected_5xx", "no_unexpected_4xx", "no_transport_failures", "action_response_accounting", "no_failed_checks", "generator_cpu_headroom", "generator_memory_headroom"];
  if (!analysis.criteria || requiredCriteria.some((key) => typeof analysis.criteria[key] !== "boolean")) throw new TypeError("run analysis criteria are incomplete");
  if (analysis.verdict === "PASS" && requiredCriteria.some((key) => analysis.criteria[key] !== true)) throw new TypeError("PASS run has a failed acceptance criterion");
  const oracle = run.oracle_report;
  const oracleVerdict = evaluateOracleReport(oracle).verdict;
  if (oracle.source_revision !== run.source_revision || oracle.fixture_sha256 !== run.fixture_snapshot_sha256) throw new TypeError("native oracle source or fixture differs from the run provenance");
  return { ...run, oracle_verdict: oracleVerdict };
}

function ratio(numerator, denominator) {
  return denominator > 0 ? numerator / denominator : null;
}

function pairHypothesis(read, submit, throughput) {
  return Object.freeze({
    read_latency: read === null ? "UNMEASURED" : read <= SCALING_LIMITS.read_p95_ratio ? "SUPPORTED" : "REFUTED",
    submit_latency: submit === null ? "UNMEASURED" : submit <= SCALING_LIMITS.submit_p95_ratio ? "SUPPORTED" : "REFUTED",
    throughput: throughput === null ? "UNMEASURED" : throughput >= SCALING_LIMITS.throughput_ratio ? "SUPPORTED" : "REFUTED",
  });
}

function usableForScaling(run) {
  const { analysis } = run;
  if (run.runner_exit_code === 99) return false;
  if (run.oracle_verdict !== "PASS") return false;
  if (analysis.verdict === "FAIL") return false;
  if (analysis.verdict === "BLOCKED" && (analysis.blocking_reasons.length !== 1 || analysis.blocking_reasons[0] !== B9_ONLY_BLOCKER)) return false;
  return analysis.criteria.read_sample_count === true &&
    analysis.criteria.submit_sample_count === true &&
    analysis.criteria.action_response_accounting === true &&
    analysis.criteria.no_transport_failures === true &&
    analysis.criteria.no_failed_checks === true &&
    analysis.criteria.generator_cpu_headroom === true &&
    analysis.criteria.generator_memory_headroom === true;
}

export function analyzeCampaign({ plan, runs }) {
  validatePlan(plan);
  if (!Array.isArray(runs) || runs.length !== 6) throw new TypeError("campaign needs exactly six run reports");
  const checkedRuns = runs.map((run) => validateRun(run, plan));
  const runIds = new Set(checkedRuns.map((run) => run.run_id));
  const combinations = new Set(checkedRuns.map((run) => `${run.dataset}:${run.repetition}`));
  if (runIds.size !== 6 || combinations.size !== 6) throw new TypeError("campaign contains duplicate run IDs or dataset/repetition combinations");

  const first = checkedRuns[0];
  for (const run of checkedRuns.slice(1)) {
    for (const key of ["source_revision", "source_tree", "candidate_manifest_sha256", "host_manifest_sha256", "telemetry_contract_sha256", "sut_config_sha256", "k6_image", "fixture_epoch_utc"]) {
      if (run[key] !== first[key]) throw new TypeError(`campaign runs have inconsistent ${key}`);
    }
  }
  for (const dataset of ["SCA-1X", "SCA-5X"]) {
    const snapshots = new Set(checkedRuns.filter((run) => run.dataset === dataset).map((run) => run.fixture_snapshot_sha256));
    if (snapshots.size !== 1) throw new TypeError(`restored ${dataset} fixture snapshot differs between repetitions`);
  }
  const snapshot1x = checkedRuns.find((run) => run.dataset === "SCA-1X").fixture_snapshot_sha256;
  const snapshot5x = checkedRuns.find((run) => run.dataset === "SCA-5X").fixture_snapshot_sha256;
  if (snapshot1x === snapshot5x) throw new TypeError("SCA-1X and SCA-5X must identify distinct normalized fixture snapshots");

  const sortedRuns = [...checkedRuns].sort((a, b) => a.dataset.localeCompare(b.dataset) || a.repetition - b.repetition);
  const runDecisions = sortedRuns.map((run) => Object.freeze({
    run_id: run.run_id,
    dataset: run.dataset,
    repetition: run.repetition,
    verdict: run.runner_exit_code === 99 ? "FAIL" : run.analysis.verdict,
    oracle_verdict: run.oracle_verdict,
    blocking_reasons: Object.freeze(run.runner_exit_code === 99
      ? [...run.analysis.blocking_reasons, "k6 threshold failure (exit code 99)"]
      : [...run.analysis.blocking_reasons]),
    observations: Object.freeze({
      server_read_p95_nearest_rank_ms: run.analysis.observations.server_read_p95_nearest_rank_ms,
      server_submit_p95_nearest_rank_ms: run.analysis.observations.server_submit_p95_nearest_rank_ms,
      throughput_responses_per_second: run.analysis.observations.throughput_responses_per_second,
    }),
  }));

  const scalingPairs = [1, 2, 3].map((repetition) => {
    const one = checkedRuns.find((run) => run.dataset === "SCA-1X" && run.repetition === repetition);
    const five = checkedRuns.find((run) => run.dataset === "SCA-5X" && run.repetition === repetition);
    const measurable = usableForScaling(one) && usableForScaling(five);
    const read = measurable ? ratio(five.analysis.observations.server_read_p95_nearest_rank_ms, one.analysis.observations.server_read_p95_nearest_rank_ms) : null;
    const submit = measurable ? ratio(five.analysis.observations.server_submit_p95_nearest_rank_ms, one.analysis.observations.server_submit_p95_nearest_rank_ms) : null;
    const throughput = measurable ? ratio(five.analysis.observations.throughput_responses_per_second, one.analysis.observations.throughput_responses_per_second) : null;
    const diagnosticOnly = measurable && (one.analysis.verdict === "BLOCKED" || five.analysis.verdict === "BLOCKED");
    return Object.freeze({
      repetition,
      comparison_status: !measurable ? "UNMEASURED" : diagnosticOnly ? "DIAGNOSTIC_ONLY" : "MEASURED",
      read_p95_ratio: read,
      submit_p95_ratio: submit,
      throughput_ratio: throughput,
      hypotheses: pairHypothesis(read, submit, throughput),
    });
  });

  const verdicts = checkedRuns.map((run) => run.runner_exit_code === 99 ? "FAIL" : run.analysis.verdict);
  const campaignVerdict = checkedRuns.some((run) => run.oracle_verdict === "FAIL") || verdicts.includes("FAIL") ? "FAIL" : verdicts.includes("BLOCKED") ? "BLOCKED" : "PASS";
  return Object.freeze({
    schema: "perf736.campaign-analysis.v1",
    profile: PROFILE.id,
    source_revision: plan.source_revision,
    campaign_verdict: campaignVerdict,
    run_decisions: Object.freeze(runDecisions),
    scaling_pairs: Object.freeze(scalingPairs),
    thresholds: Object.freeze({ ...SCALING_LIMITS }),
    averaging: "NONE: six independent run decisions and three paired SCA comparisons are retained",
  });
}
