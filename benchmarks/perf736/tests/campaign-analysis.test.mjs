import test from "node:test";
import assert from "node:assert/strict";
import { analyzeCampaign } from "../campaign-analysis.mjs";
import { K6_IMAGE } from "../campaign-plan.mjs";
import { REQUIRED_CHECKS } from "../correctness-oracle.mjs";
import { classifyK6Result } from "../k6-result.mjs";

const SOURCE = "a".repeat(40);
const SHA = (digit) => digit.repeat(64);
const EPOCH = "2026-12-03T00:00:00.000Z";

function run(dataset, repetition, overrides = {}) {
  const scale = dataset === "SCA-1X" ? 1 : 1.49;
  const analysis = {
    schema: "perf736.run-analysis.v1",
    verdict: "PASS",
    blocking_reasons: [],
    plateau: { start_ms: 1_000, end_ms: 601_000, duration_seconds: 600 },
    observations: {
      server_successful_read_samples: 1000,
      server_accepted_submit_samples: 500,
      server_read_p95_nearest_rank_ms: 100 * scale,
      server_submit_p95_nearest_rank_ms: 200 * scale,
      throughput_responses_per_second: dataset === "SCA-1X" ? 100 : 85,
      unexpected_5xx_fraction: 0,
      unexpected_4xx_count: 0,
      transport_failure_count: 0,
      selected_action_count: 1500,
      completed_action_count: 1500,
      completed_responses: 1500,
      failed_check_count: 0,
      load_host_cpu_p95_percent: 50,
      load_host_rss_peak_bytes: 1024,
    },
    criteria: {
      read_sample_count: true,
      read_p95: true,
      submit_sample_count: true,
      submit_p95: true,
      unexpected_5xx: true,
      no_unexpected_4xx: true,
      action_response_accounting: true,
      no_transport_failures: true,
      no_failed_checks: true,
      generator_cpu_headroom: true,
      generator_memory_headroom: true,
    },
  };
  return {
    schema: "perf736.run-provenance.v1",
    run_id: `${dataset}-r${repetition}`,
    execution_status: "COMPLETED",
    runner_exit_code: 0,
    dataset,
    repetition,
    profile: "PERF-736-V1",
    source_revision: SOURCE,
    source_tree: "b".repeat(40),
    fixture_epoch_utc: EPOCH,
    fixture_snapshot_sha256: dataset === "SCA-1X" ? SHA("1") : SHA("5"),
    candidate_manifest_sha256: SHA("c"),
    host_manifest_sha256: SHA("2"),
    telemetry_contract_sha256: SHA("6"),
    sut_config_sha256: SHA("3"),
    k6_image: K6_IMAGE,
    analysis,
    oracle_report: oracleReport(dataset),
    ...overrides,
  };
}

function oracleReport(dataset, checks = Object.fromEntries(REQUIRED_CHECKS.map((key) => [key, 0]))) {
  return {
    schema: "perf736.oracle.v1",
    evidence_source: "native_postgres_read_only_snapshot",
    source_revision: SOURCE,
    expected_alembic_revision: "0001",
    observed_alembic_revision: "0001",
    fixture_sha256: dataset === "SCA-1X" ? SHA("1") : SHA("5"),
    checks,
  };
}

function campaign(overrides = []) {
  const runs = ["SCA-1X", "SCA-5X"].flatMap((dataset) =>
    [1, 2, 3].map((repetition) => run(dataset, repetition, overrides.find((item) => item.run_id === `${dataset}-r${repetition}`) || {})));
  return {
    plan: {
      schema: "perf736.campaign-plan.v1",
      profile: "PERF-736-V1",
      source_revision: SOURCE,
      fixture_epoch_utc: EPOCH,
      tool: { name: "k6", version: "2.4.0", image: K6_IMAGE },
      runs: ["SCA-1X", "SCA-5X"].flatMap((dataset) => [1, 2, 3].map((repetition) => ({ dataset, repetition }))),
    },
    runs,
  };
}

test("campaign compares all six independent runs and three paired SCA hypotheses", () => {
  const report = analyzeCampaign(campaign());
  assert.equal(report.schema, "perf736.campaign-analysis.v1");
  assert.equal(report.campaign_verdict, "PASS");
  assert.equal(report.run_decisions.length, 6);
  assert.deepEqual(report.scaling_pairs.map((pair) => pair.repetition), [1, 2, 3]);
  for (const pair of report.scaling_pairs) {
    assert.equal(pair.read_p95_ratio, 1.49);
    assert.equal(pair.submit_p95_ratio, 1.49);
    assert.equal(pair.throughput_ratio, 0.85);
    assert.deepEqual(pair.hypotheses, {
      read_latency: "SUPPORTED",
      submit_latency: "SUPPORTED",
      throughput: "SUPPORTED",
    });
  }
});

test("one failed run fails the campaign without averaging it away", () => {
  const failed = run("SCA-5X", 2);
  failed.analysis.verdict = "FAIL";
  failed.analysis.blocking_reasons = ["approved performance target failed"];
  const report = analyzeCampaign(campaign([{ run_id: failed.run_id, analysis: failed.analysis }]));
  assert.equal(report.campaign_verdict, "FAIL");
  assert.equal(report.run_decisions.find((entry) => entry.run_id === failed.run_id).verdict, "FAIL");
  assert.equal(report.run_decisions.filter((entry) => entry.verdict === "PASS").length, 5);
});

test("a measured per-run SUT target failure fails the campaign and leaves its pair unmeasured", () => {
  const failed = run("SCA-5X", 2);
  failed.analysis.verdict = "FAIL";
  failed.analysis.criteria.submit_p95 = false;
  failed.analysis.observations.server_submit_p95_nearest_rank_ms = 3001;
  failed.analysis.blocking_reasons = ["accepted SUT target failed: submit p95"];
  const report = analyzeCampaign(campaign([{ run_id: failed.run_id, analysis: failed.analysis }]));
  assert.equal(report.campaign_verdict, "FAIL");
  assert.equal(report.run_decisions.find((entry) => entry.run_id === failed.run_id).verdict, "FAIL");
  assert.equal(report.scaling_pairs[1].comparison_status, "UNMEASURED");
});

test("campaign fails closed on missing or duplicate run identities", () => {
  const input = campaign();
  assert.throws(() => analyzeCampaign({ ...input, runs: input.runs.slice(1) }), /exactly six|missing/);
  const duplicate = [...input.runs];
  duplicate[5] = { ...duplicate[4] };
  assert.throws(() => analyzeCampaign({ ...input, runs: duplicate }), /duplicate|combination/);
});

test("campaign rejects inconsistent source, config, image, or restored fixture snapshots", () => {
  for (const overrides of [
    [{ run_id: "SCA-1X-r2", source_revision: "b".repeat(40) }],
    [{ run_id: "SCA-5X-r3", sut_config_sha256: SHA("4") }],
    [{ run_id: "SCA-1X-r1", k6_image: "unpinned" }],
    [{ run_id: "SCA-5X-r2", fixture_snapshot_sha256: SHA("9") }],
  ]) assert.throws(() => analyzeCampaign(campaign(overrides)), /source|config|image|snapshot|fixture/i);
});

test("blocked run keeps campaign blocked and its paired ratio unmeasured", () => {
  const blocked = run("SCA-5X", 1);
  blocked.analysis.verdict = "BLOCKED";
  blocked.analysis.blocking_reasons = ["server timing evidence is missing"];
  const report = analyzeCampaign(campaign([{ run_id: blocked.run_id, analysis: blocked.analysis }]));
  assert.equal(report.campaign_verdict, "BLOCKED");
  assert.equal(report.scaling_pairs[0].read_p95_ratio, null);
  assert.equal(report.scaling_pairs[0].hypotheses.read_latency, "UNMEASURED");
});

test("missing server percentiles remain a BLOCKED campaign report instead of becoming a parse error", () => {
  const blocked = run("SCA-5X", 1);
  blocked.analysis.verdict = "BLOCKED";
  blocked.analysis.blocking_reasons = ["server-linked timing evidence is missing", "B9 integrated verification is required before PERF-736 acceptance"];
  blocked.analysis.observations.server_successful_read_samples = 0;
  blocked.analysis.observations.server_accepted_submit_samples = 0;
  blocked.analysis.observations.server_read_p95_nearest_rank_ms = null;
  blocked.analysis.observations.server_submit_p95_nearest_rank_ms = null;
  blocked.analysis.criteria.read_sample_count = false;
  blocked.analysis.criteria.submit_sample_count = false;
  blocked.analysis.criteria.read_p95 = false;
  blocked.analysis.criteria.submit_p95 = false;
  const report = analyzeCampaign(campaign([{ run_id: blocked.run_id, analysis: blocked.analysis }]));
  assert.equal(report.campaign_verdict, "BLOCKED");
  assert.equal(report.scaling_pairs[0].comparison_status, "UNMEASURED");
});

test("B9-only analysis blockers permit calibration diagnostics but never campaign acceptance", () => {
  const blocked = run("SCA-1X", 1);
  blocked.analysis.verdict = "BLOCKED";
  blocked.analysis.blocking_reasons = ["B9 integrated verification is required before PERF-736 acceptance"];
  const report = analyzeCampaign(campaign([{ run_id: blocked.run_id, analysis: blocked.analysis }]));
  assert.equal(report.campaign_verdict, "BLOCKED");
  assert.equal(report.scaling_pairs[0].comparison_status, "DIAGNOSTIC_ONLY");
  assert.equal(report.scaling_pairs[0].hypotheses.read_latency, "SUPPORTED");
});

test("campaign rejects interrupted provenance and contradictory PASS reports", () => {
  assert.throws(() => analyzeCampaign(campaign([{ run_id: "SCA-1X-r1", execution_status: "RUNNING" }])), /did not complete/);
  const report = run("SCA-1X", 1);
  report.analysis.blocking_reasons = ["B9 integrated verification is required before PERF-736 acceptance"];
  assert.throws(() => analyzeCampaign(campaign([{ run_id: report.run_id, analysis: report.analysis }])), /conflicts/);
});

test("campaign rejects PASS criteria that contradict measured SUT observations", () => {
  const contradictory = run("SCA-5X", 3);
  contradictory.analysis.observations.server_read_p95_nearest_rank_ms = 2001;
  assert.throws(
    () => analyzeCampaign(campaign([{ run_id: contradictory.run_id, analysis: contradictory.analysis }])),
    /criteria.*observation|observation.*criteria/i,
  );
});

test("campaign rejects a B9-only BLOCKED report that hides a measured SUT target miss", () => {
  const hidden = run("SCA-5X", 1);
  hidden.analysis.verdict = "BLOCKED";
  hidden.analysis.criteria.read_p95 = false;
  hidden.analysis.observations.server_read_p95_nearest_rank_ms = 2001;
  hidden.analysis.blocking_reasons = ["B9 integrated verification is required before PERF-736 acceptance"];
  assert.throws(
    () => analyzeCampaign(campaign([{ run_id: hidden.run_id, analysis: hidden.analysis }])),
    /target.*failure|criteria.*observation|observation.*criteria/i,
  );
});

test("k6 threshold breach is a completed measurement that fails acceptance", () => {
  assert.deepEqual(classifyK6Result(0), { execution_status: "COMPLETED", runner_exit_code: 0, thresholds_passed: true });
  assert.deepEqual(classifyK6Result(99), { execution_status: "COMPLETED", runner_exit_code: 99, thresholds_passed: false });
  assert.deepEqual(classifyK6Result(97), { execution_status: "FAILED", runner_exit_code: 97, thresholds_passed: false });

  const thresholdBreach = run("SCA-5X", 1, { runner_exit_code: 99 });
  thresholdBreach.analysis.verdict = "FAIL";
  thresholdBreach.analysis.blocking_reasons = ["k6 threshold breached"];
  const report = analyzeCampaign(campaign([{ run_id: thresholdBreach.run_id, ...thresholdBreach }]));
  assert.equal(report.campaign_verdict, "FAIL");
  assert.equal(report.run_decisions.find((entry) => entry.run_id === thresholdBreach.run_id).verdict, "FAIL");
});

test("campaign rejects a threshold-breached k6 run reported as PASS", () => {
  assert.throws(() => analyzeCampaign(campaign([{ run_id: "SCA-1X-r1", runner_exit_code: 99 }])), /threshold|PASS/i);
});

test("measured k6 threshold failure stays FAIL even when B9 keeps acceptance blocked", () => {
  const thresholdBlocked = run("SCA-5X", 1, { runner_exit_code: 99 });
  thresholdBlocked.analysis.verdict = "BLOCKED";
  thresholdBlocked.analysis.blocking_reasons = ["B9 integrated verification is required before PERF-736 acceptance"];
  const report = analyzeCampaign(campaign([{ run_id: thresholdBlocked.run_id, ...thresholdBlocked }]));
  assert.equal(report.campaign_verdict, "FAIL");
  assert.equal(report.run_decisions.find((entry) => entry.run_id === thresholdBlocked.run_id).verdict, "FAIL");
  assert.ok(report.run_decisions.find((entry) => entry.run_id === thresholdBlocked.run_id).blocking_reasons.includes("k6 threshold failure (exit code 99)"));
  assert.equal(report.scaling_pairs[0].comparison_status, "UNMEASURED");
});

test("campaign requires matching native PostgreSQL oracle evidence and fails on invariant violations", () => {
  const wrongSource = run("SCA-1X", 1);
  wrongSource.oracle_report = { ...wrongSource.oracle_report, evidence_source: "synthetic" };
  assert.throws(() => analyzeCampaign(campaign([{ run_id: wrongSource.run_id, oracle_report: wrongSource.oracle_report }])), /native PostgreSQL/);
  const violation = run("SCA-5X", 2);
  violation.oracle_report = oracleReport("SCA-5X", { ...violation.oracle_report.checks, allocation_unique: 1 });
  const report = analyzeCampaign(campaign([{ run_id: violation.run_id, oracle_report: violation.oracle_report }]));
  assert.equal(report.campaign_verdict, "FAIL");
  assert.equal(report.run_decisions.find((entry) => entry.run_id === violation.run_id).oracle_verdict, "FAIL");
});

test("SCA boundary values follow ADR-007 inclusive ratios exactly", () => {
  const input = campaign();
  for (const item of input.runs) {
    if (item.dataset === "SCA-5X") {
      item.analysis.observations.server_read_p95_nearest_rank_ms = 150;
      item.analysis.observations.server_submit_p95_nearest_rank_ms = 300;
      item.analysis.observations.throughput_responses_per_second = 85;
    }
  }
  const report = analyzeCampaign(input);
  assert.deepEqual(report.scaling_pairs[0].hypotheses, {
    read_latency: "SUPPORTED",
    submit_latency: "SUPPORTED",
    throughput: "SUPPORTED",
  });
});

test("campaign analysis CLI preserves all run decisions and refuses to overwrite reports", async () => {
  const { mkdir, mkdtemp, writeFile, readFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { spawnSync } = await import("node:child_process");
  const dir = await mkdtemp(join(tmpdir(), "perf736-campaign-"));
  const input = join(dir, "evidence.json");
  const output = join(dir, "report.json");
  const planPath = join(dir, "campaign-plan.json");
  const runOutput = join(dir, "run-directory-report.json");
  try {
    const evidence = campaign();
    await writeFile(input, JSON.stringify(evidence));
    await writeFile(planPath, JSON.stringify(evidence.plan));
    const cli = new URL("../analyze-campaign.mjs", import.meta.url);
    const args = [cli.pathname.replace(/^\/(\w:)/, "$1"), `--input=${input}`, `--output=${output}`];
    const result = spawnSync(process.execPath, args, { encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    const report = JSON.parse(await readFile(output, "utf8"));
    assert.equal(report.run_decisions.length, 6);
    assert.equal(report.scaling_pairs.length, 3);
    const noOverwrite = spawnSync(process.execPath, args, { encoding: "utf8" });
    assert.notEqual(noOverwrite.status, 0);
    assert.match(noOverwrite.stderr, /EEXIST/);

    const runDirs = [];
    for (const [index, runEvidence] of evidence.runs.entries()) {
      const runDir = join(dir, `run-${index + 1}`);
      await mkdir(runDir);
      runDirs.push(runDir);
      const { analysis, oracle_report, ...provenance } = runEvidence;
      await Promise.all([
        writeFile(join(runDir, "run-provenance.json"), JSON.stringify(provenance)),
        writeFile(join(runDir, "run-analysis.json"), JSON.stringify(analysis)),
        writeFile(join(runDir, "oracle-report.json"), JSON.stringify(oracle_report)),
      ]);
    }
    const runDirectoryArgs = [cli.pathname.replace(/^\/(\w:)/, "$1"), `--plan=${planPath}`, ...runDirs.map((path) => `--run-dir=${path}`), `--output=${runOutput}`];
    const runDirectoryResult = spawnSync(process.execPath, runDirectoryArgs, { encoding: "utf8" });
    assert.equal(runDirectoryResult.status, 0, runDirectoryResult.stderr);
    const runDirectoryReport = JSON.parse(await readFile(runOutput, "utf8"));
    assert.equal(runDirectoryReport.campaign_verdict, "PASS");
    assert.equal(runDirectoryReport.run_decisions.length, 6);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
