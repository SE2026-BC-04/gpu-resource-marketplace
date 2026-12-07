import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { PROFILE, ACTIONS, deterministicUnit, selectAction, selectFixtureItem, scenarioOptions, validateAccountsManifest } from "../profile.mjs";
import { buildFixturePlan, compareBaselinePreserved } from "../fixture-plan.mjs";
import { buildAccountsManifest } from "../accounts.mjs";
import { evaluateOracleReport, REQUIRED_CHECKS, compareSnapshotCounts } from "../correctness-oracle.mjs";
import { REQUIRED_TELEMETRY, validateTelemetryContract, validateTelemetrySamples } from "../telemetry.mjs";
import { ACCEPTANCE_SUITES, planAcceptance, summarizeJUnitXml } from "../acceptance.mjs";
import { analyzeRun, GENERATOR_LIMITS } from "../analyze-run.mjs";

const perf736Source = await readFile(new URL("../perf736.js", import.meta.url), "utf8");

function completeRunEvidence({ selectedActions = 1500, completedActions = 1500, failedChecks = 0 } = {}) {
  const startMs = 100_000;
  const endMs = startMs + 600_000;
  const telemetrySamples = REQUIRED_TELEMETRY.flatMap((metric) => Array.from({ length: 600 }, (_, index) => ({
    metric,
    timestamp_ms: startMs + index * 1000,
    value: metric === "load_host_cpu_percent" ? 50 : metric === "load_host_rss_bytes" ? 1024 : 1,
  })));
  const k6Points = [];
  const requests = [];
  for (let index = 0; index < 1500; index += 1) {
    const requestId = `request-${index}`;
    const timestamp_ms = startMs + (index % 600) * 1000;
    const operation = index < 1000 ? "read" : "submit";
    requests.push({ request_id: requestId, timestamp_ms, duration_ms: 100, operation });
    k6Points.push({ metric: "perf736_all_responses", value: 1, timestamp_ms, tags: { phase: "plateau", request_id: requestId } });
    if (operation === "read") k6Points.push({ metric: "perf736_read_latency_ms", value: 100, timestamp_ms, tags: { phase: "plateau" } });
    else k6Points.push({ metric: "perf736_submit_latency_ms", value: 200, timestamp_ms, tags: { phase: "plateau" } });
  }
  k6Points.push({ metric: "perf736_selected_actions", value: selectedActions, timestamp_ms: startMs, tags: { phase: "plateau" } });
  k6Points.push({ metric: "perf736_completed_actions", value: completedActions, timestamp_ms: startMs, tags: { phase: "plateau" } });
  k6Points.push({ metric: "perf736_failed_checks", value: failedChecks, timestamp_ms: startMs, tags: { phase: "plateau" } });
  return {
    k6Points,
    telemetrySamples,
    startMs,
    endMs,
    serverEvidence: { schema: "perf736.server-timing.v1", start_ms: startMs, end_ms: endMs, samples: requests },
    cohortEvidence: {
      schema: "perf736.role-cohort.v1",
      start_ms: startMs,
      end_ms: endMs,
      samples: Array.from({ length: 600 }, (_, index) => ({
        timestamp_ms: startMs + index * 1000,
        CLIENT: PROFILE.roles.CLIENT,
        WORKER: PROFILE.roles.WORKER,
        ADMIN: PROFILE.roles.ADMIN,
      })),
    },
  };
}

test("PERF-736-V1 profile is fixed to the approved cohort and schedule", () => {
  assert.deepEqual(PROFILE.roles, { CLIENT: 552, WORKER: 147, ADMIN: 37 });
  assert.deepEqual([PROFILE.rampSeconds, PROFILE.plateauSeconds, PROFILE.seed, PROFILE.repetitions], [120, 600, 20261017, 3]);
  assert.deepEqual(Object.fromEntries(Object.entries(ACTIONS).map(([role, actions]) => [role, actions.reduce((sum, action) => sum + action.weight, 0)])), { CLIENT: 100, WORKER: 100, ADMIN: 100 });
  const scenarios = scenarioOptions();
  assert.equal(scenarios.client.stages[0].duration, "120s");
  assert.equal(scenarios.client.stages[1].duration, "600s");
  assert.equal(scenarios.worker.stages[0].target, 147);
});

test("workload choices are deterministic and reproduce the approved weighted mix", () => {
  assert.equal(deterministicUnit(PROFILE.seed, "user-1", "CLIENT", 1, 1), deterministicUnit(PROFILE.seed, "user-1", "CLIENT", 1, 1));
  assert.notEqual(deterministicUnit(PROFILE.seed, "user-1", "CLIENT", 1, 1), deterministicUnit(PROFILE.seed, "user-2", "CLIENT", 1, 1));
  for (const [role, actions] of Object.entries(ACTIONS)) {
    const counts = new Map(actions.map((action) => [action.id, 0]));
    for (let vu = 1; vu <= PROFILE.roles[role]; vu += 1) {
      for (let iteration = 1; iteration <= 500; iteration += 1) counts.set(selectAction(role, PROFILE.seed, `profile-${vu}`, vu, iteration).id, counts.get(selectAction(role, PROFILE.seed, `profile-${vu}`, vu, iteration).id) + 1);
    }
    const total = [...counts.values()].reduce((sum, count) => sum + count, 0);
    for (const action of actions) {
      const rate = counts.get(action.id) / total;
      assert.ok(Math.abs(rate - action.weight / 100) < 0.015, `${role}.${action.id} observed ${rate}`);
    }
  }
});

test("fixture selection uses k6's zero-based iteration ordinal", () => {
  const rows = ["first", "middle", "last"];
  assert.equal(selectFixtureItem(rows, 0), "first");
  assert.equal(selectFixtureItem(rows, 2), "last");
  assert.equal(selectFixtureItem(rows, 3), "first");
  assert.throws(() => selectFixtureItem([], 0), /non-empty/);
});

test("real k6 workload imports and applies the fixture selector to its zero-based iteration", () => {
  assert.match(perf736Source, /import\s*\{[^}]*\bselectFixtureItem\b[^}]*\}\s*from\s*["']\.\/profile\.mjs["']/s);
  assert.match(perf736Source, /selectFixtureItem\(items,\s*exec\.vu\.iterationInScenario\)/);
  const fixtures = [{ id: "first" }, { id: "last" }];
  assert.equal(selectFixtureItem(fixtures, 0), fixtures[0]);
  assert.equal(selectFixtureItem(fixtures, 1), fixtures[1]);
  assert.equal(selectFixtureItem(fixtures, 2), fixtures[0]);
});

test("fixture plan matches exact dataset row counts and preserves SCA-1X prefix in SCA-5X", () => {
  const epoch = "2026-12-03T00:00:00.000Z";
  const one = buildFixturePlan("SCA-1X", { sourceRevision: "a".repeat(40), fixtureEpochUtc: epoch });
  const five = buildFixturePlan("SCA-5X", { sourceRevision: "a".repeat(40), fixtureEpochUtc: epoch });
  assert.deepEqual(one.counts, { clients: 552, admins: 37, workers: 200, active_workers: 147, listings: 600, terminal_jobs: 12000, queued_jobs: 600 });
  assert.deepEqual(five.counts, { clients: 552, admins: 37, workers: 1000, active_workers: 147, listings: 3000, terminal_jobs: 60000, queued_jobs: 3000 });
  assert.ok(compareBaselinePreserved(one, five));
  const editListings = one.listings.filter((item) => item.reserved_for_worker_price_edit).map((item) => item.id);
  const submitListings = new Set(one.terminal_jobs.map((item) => item.listing_id));
  assert.equal(editListings.length, 147);
  assert.ok(editListings.every((id) => !submitListings.has(id)));
  assert.equal(one.terminal_jobs.every((job) => job.terminal_age_days >= 1 && job.terminal_age_days <= 7), true);
});

test("account manifest rejects wrong identity counts, duplicates, missing tokens and wrong dataset", () => {
  const accounts = Object.fromEntries(Object.entries(PROFILE.roles).map(([role, count]) => [role, Array.from({ length: count }, (_, i) => ({ profile_id: `00000000-0000-4000-8000-${String(i + 1).padStart(12, "0")}`, access_token: `test-only-account-token-${role}-${i}-not-a-credential` }))]));
  const valid = { schema: "perf736.accounts.v1", dataset: "SCA-1X", source_revision: "b".repeat(40), fixture_sha256: "c".repeat(64), accounts };
  assert.equal(validateAccountsManifest(valid, "SCA-1X"), valid);
  assert.throws(() => validateAccountsManifest({ ...valid, dataset: "SCA-5X" }, "SCA-1X"), /mismatch/);
  assert.throws(() => validateAccountsManifest({ ...valid, accounts: { ...accounts, CLIENT: accounts.CLIENT.slice(1) } }, "SCA-1X"), /552 CLIENT/);
});

test("account binding is identity-exact and retains only the fixture's authorized targets", () => {
  const plan = buildFixturePlan("SCA-1X", { sourceRevision: "a".repeat(40), fixtureEpochUtc: "2026-12-03T00:00:00.000Z" });
  const planned = {
    CLIENT: plan.client_accounts,
    WORKER: plan.workers.filter((worker) => worker.active_test_worker),
    ADMIN: plan.admin_accounts,
  };
  const actors = {
    schema: "perf736.actor-tokens.v1",
    source_revision: plan.source_revision,
    accounts: Object.fromEntries(Object.entries(planned).map(([role, rows]) => [role, rows.map((row) => ({
      profile_id: row.user_id,
      access_token: `test-only-token-${row.user_id}-not-a-credential`,
      ...(role === "ADMIN" ? { review_targets: [{ kind: "reputation", worker_id: plan.workers[0].id }, { kind: "dispute", job_id: plan.terminal_jobs[0].id }] } : {}),
    }))])),
  };
  const manifest = buildAccountsManifest(plan, actors, "b".repeat(64));
  assert.deepEqual(Object.fromEntries(Object.entries(manifest.accounts).map(([role, rows]) => [role, rows.length])), PROFILE.roles);
  assert.ok(manifest.accounts.CLIENT.every((account) => account.signed_result_job_ids.length > 0));
  assert.ok(manifest.accounts.WORKER.every((account) => account.reserved_price_listings.length === 1));
  assert.deepEqual(manifest.accounts.ADMIN[0].review_targets.map((target) => target.kind), ["reputation", "dispute"]);
  assert.throws(() => buildAccountsManifest(plan, { ...actors, accounts: { ...actors.accounts, ADMIN: [] } }, "b".repeat(64)), /count differ/);
  assert.throws(() => buildAccountsManifest(plan, actors, "bad-hash"), /SHA-256/);
});

test("acceptance oracle requires native evidence and every correctness check", () => {
  const report = { schema: "perf736.oracle.v1", evidence_source: "native_postgres_read_only_snapshot", source_revision: "d".repeat(40), fixture_sha256: "e".repeat(64), expected_alembic_revision: "0008", observed_alembic_revision: "0008", checks: Object.fromEntries(REQUIRED_CHECKS.map((key) => [key, 0])) };
  assert.equal(evaluateOracleReport(report).verdict, "PASS");
  assert.equal(evaluateOracleReport({ ...report, checks: { ...report.checks, release_counter_consistent: 1 } }).verdict, "FAIL");
  assert.throws(() => evaluateOracleReport({ ...report, evidence_source: "synthetic" }), /native PostgreSQL/);
  assert.throws(() => evaluateOracleReport({ ...report, observed_alembic_revision: "0007" }), /revision/);
  assert.throws(() => evaluateOracleReport({ ...report, checks: {} }), /incomplete/);
  assert.deepEqual(compareSnapshotCounts({ fixture_sha256: "f", accepted_submissions: 1, allocation_rows: 1, released_allocation_rows: 0, settlement_rows: 0 }, { fixture_sha256: "f", accepted_submissions: 2, allocation_rows: 2, released_allocation_rows: 1, settlement_rows: 1 }), { accepted_submissions: 1, allocation_rows: 1, released_allocation_rows: 1, settlement_rows: 1 });
});

test("telemetry contract requires all A6 observations and rejects gaps/out-of-window samples", () => {
  const contract = { schema: "perf736.telemetry-contract.v1", source_revision: "f".repeat(40), queries: Object.fromEntries(REQUIRED_TELEMETRY.map((name) => [name, `approved-query:${name}`])) };
  assert.equal(validateTelemetryContract(contract), contract);
  const samples = REQUIRED_TELEMETRY.flatMap((metric) => [0, 1000, 2000].map((timestamp_ms) => ({ metric, timestamp_ms, value: 1 })));
  assert.equal(validateTelemetrySamples(samples, { startMs: 0, endMs: 3000 })["load_host_cpu_percent"], 3);
  assert.throws(() => validateTelemetryContract({ ...contract, queries: {} }), /missing/);
  const missingLeadingWindow = samples.filter((sample) => !(sample.metric === "load_host_cpu_percent" && sample.timestamp_ms < 2000));
  assert.throws(() => validateTelemetrySamples(missingLeadingWindow, { startMs: 0, endMs: 3000 }), /window|insufficient|gap/);
});

test("client-only run analysis is diagnostic and cannot claim PERF acceptance", () => {
  const telemetrySamples = REQUIRED_TELEMETRY.flatMap((metric) => [0, 1000, 2000].map((timestamp_ms) => ({
    metric,
    timestamp_ms,
    value: metric === "load_host_cpu_percent" ? 80 : metric === "load_host_rss_bytes" ? GENERATOR_LIMITS.memory_peak_bytes : 1,
  })));
  const k6Points = [];
  for (let i = 0; i < 1000; i += 1) k6Points.push({ metric: "perf736_read_latency_ms", value: 2000, timestamp_ms: i, tags: { phase: "plateau" } });
  for (let i = 0; i < 500; i += 1) k6Points.push({ metric: "perf736_submit_latency_ms", value: 3000, timestamp_ms: i, tags: { phase: "plateau" } });
  for (let i = 0; i < 1500; i += 1) k6Points.push({ metric: "perf736_all_responses", value: 1, timestamp_ms: i, tags: { phase: "plateau" } });
  k6Points.push({ metric: "perf736_unexpected_5xx", value: 4, timestamp_ms: 1501, tags: { phase: "plateau" } });
  k6Points.push({ metric: "perf736_unexpected_4xx", value: 7, timestamp_ms: 1502, tags: { phase: "plateau" } });
  k6Points.push({ metric: "perf736_transport_failures", value: 3, timestamp_ms: 1503, tags: { phase: "plateau" } });
  const diagnostic = analyzeRun({ k6Points, telemetrySamples, startMs: 0, endMs: 3000 });
  assert.equal(diagnostic.verdict, "BLOCKED");
  assert.equal(diagnostic.observations.read_p95_nearest_rank_ms, 2000);
  assert.equal(diagnostic.observations.submit_p95_nearest_rank_ms, 3000);
  assert.equal(diagnostic.criteria.read_p95, true);
  assert.equal(diagnostic.criteria.submit_p95, true);
  assert.equal(diagnostic.observations.unexpected_5xx_count, 4);
  assert.equal(diagnostic.observations.unexpected_4xx_count, 7);
  assert.equal(diagnostic.observations.transport_failure_count, 3);
  assert.equal(diagnostic.criteria.unexpected_5xx, true);
  assert.equal(diagnostic.criteria.no_unexpected_4xx, false);
  assert.equal(diagnostic.criteria.no_transport_failures, false);
  assert.ok(diagnostic.blocking_reasons.includes("exact 600-second window required"));
  assert.ok(diagnostic.blocking_reasons.includes("server-linked timing evidence is missing"));
  assert.ok(diagnostic.blocking_reasons.includes("per-second role cohort evidence is missing"));
  assert.throws(() => analyzeRun({ k6Points: [...k6Points, { metric: "perf736_read_latency_ms", value: 1, timestamp_ms: 3000, tags: { phase: "plateau" } }], telemetrySamples, startMs: 0, endMs: 3000 }), /outside plateau window/);
  assert.throws(() => analyzeRun({ k6Points: [...k6Points, { metric: "perf736_read_latency_ms", value: 1, timestamp_ms: 1, tags: { phase: "plateau" } }], telemetrySamples, startMs: 0, endMs: 3000 }), /inconsistent request counts/);
  const missingPointTimes = analyzeRun({ k6Points: k6Points.map(({ timestamp_ms, ...point }) => point), telemetrySamples, startMs: 0, endMs: 3000 });
  assert.equal(missingPointTimes.verdict, "BLOCKED");
  assert.ok(missingPointTimes.blocking_reasons.includes("timestamped plateau samples are missing"));
  const fakeEvidence = analyzeRun({
    k6Points,
    telemetrySamples,
    startMs: 0,
    endMs: 3000,
    serverEvidence: { schema: "perf736.server-timing.v1", start_ms: 0, end_ms: 3000, samples: [] },
    cohortEvidence: { schema: "perf736.role-cohort.v1", start_ms: 0, end_ms: 3000, samples: [] },
  });
  assert.equal(fakeEvidence.verdict, "BLOCKED");
  assert.ok(fakeEvidence.blocking_reasons.includes("server timing evidence is not exact-window and request-linked"));
  assert.ok(fakeEvidence.blocking_reasons.includes("per-second role cohort evidence does not cover the exact approved cohort/window"));
});

test("complete-looking client metrics stay BLOCKED until B9 and dropped actions or failed checks cannot pass", () => {
  const complete = analyzeRun(completeRunEvidence());
  assert.equal(complete.criteria.read_sample_count, true);
  assert.equal(complete.criteria.submit_sample_count, true);
  assert.equal(complete.criteria.action_response_accounting, true);
  assert.equal(complete.criteria.no_failed_checks, true);
  assert.equal(complete.verdict, "BLOCKED");
  assert.ok(complete.blocking_reasons.includes("B9 integrated verification is required before PERF-736 acceptance"));

  const skippedAction = analyzeRun(completeRunEvidence({ selectedActions: 1501, completedActions: 1500, failedChecks: 1 }));
  assert.equal(skippedAction.verdict, "BLOCKED");
  assert.equal(skippedAction.criteria.action_response_accounting, false);
  assert.equal(skippedAction.criteria.no_failed_checks, false);
  assert.equal(skippedAction.observations.dropped_action_count, 1);
  assert.equal(skippedAction.observations.failed_check_count, 1);
});

test("acceptance plan reuses existing paths and blocks full runtime by default", () => {
  assert.ok(ACCEPTANCE_SUITES["TV1-T01"].length > 0);
  const integration = planAcceptance(["TV1-T16"], () => true, {});
  assert.equal(integration[0].status, "BLOCKED");
  const components = planAcceptance(["TV1-T04"], () => true, {});
  assert.equal(components[0].status, "READY_COMPONENT");
  const missing = planAcceptance(["TV1-T04"], () => false, {});
  assert.equal(missing[0].status, "BLOCKED");
  for (const id of ["TV1-T16", "D-19", "GATE-B"]) {
    const result = planAcceptance([id], () => true, { PHASE2_INTEGRATED_CANDIDATE: "1", PHASE2_GATE_ACCEPTANCE: "1" })[0];
    assert.equal(result.status, "READY_COMPONENT");
    assert.equal(result.phase2_acceptance, "BLOCKED");
    assert.match(result.phase2_reason, /component evidence only/);
  }
});

test("acceptance JUnit summary fails closed on skips, xfails, and empty test reports", () => {
  assert.deepEqual(summarizeJUnitXml('<testsuite tests="3" failures="0" errors="0" skipped="0"/>'), {
    tests: 3, failures: 0, errors: 0, skipped: 0, component_status: "PASS", phase2_acceptance: "BLOCKED",
  });
  const skipped = summarizeJUnitXml('<testsuite tests="3" failures="0" errors="0" skipped="1"/>');
  assert.equal(skipped.component_status, "BLOCKED");
  assert.equal(skipped.skipped, 1);
  const xfailed = summarizeJUnitXml('<testsuite tests="3" failures="0" errors="0"><testcase name="x"><skipped message="xfail"/></testcase></testsuite>');
  assert.equal(xfailed.component_status, "BLOCKED");
  assert.equal(xfailed.skipped, 1);
  assert.equal(summarizeJUnitXml('<testsuite tests="0" failures="0" errors="0"/>').component_status, "BLOCKED");
  assert.equal(summarizeJUnitXml('<testsuite tests="2" failures="1" errors="0" skipped="0"/>').component_status, "FAIL");
});


test("request correlation is unique, deterministic, and attached to HTTP and raw response metric", async () => {
  const { correlationId } = await import("../profile.mjs");
  const first = correlationId("SCA-1X", 1, 1, 0);
  assert.equal(first, correlationId("SCA-1X", 1, 1, 0));
  assert.notEqual(first, correlationId("SCA-1X", 1, 1, 1));
  assert.notEqual(first, correlationId("SCA-1X", 1, 2, 0));
  assert.notEqual(first, correlationId("SCA-5X", 1, 1, 0));
  assert.throws(() => correlationId("SCA-1X", 1, 0, 0));
  const source = await readFile(new URL("../perf736.js", import.meta.url), "utf8");
  assert.match(source, /request_id:\s*requestId/);
  assert.match(source, /["']X-Perf736-Request-Id["']:\s*requestId/);
});
