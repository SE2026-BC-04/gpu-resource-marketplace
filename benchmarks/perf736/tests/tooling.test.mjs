import test from "node:test";
import assert from "node:assert/strict";
import { PROFILE, ACTIONS, deterministicUnit, selectAction, scenarioOptions, validateAccountsManifest } from "../profile.mjs";
import { buildFixturePlan, compareBaselinePreserved } from "../fixture-plan.mjs";
import { buildAccountsManifest } from "../accounts.mjs";
import { evaluateOracleReport, REQUIRED_CHECKS, compareSnapshotCounts } from "../correctness-oracle.mjs";
import { REQUIRED_TELEMETRY, validateTelemetryContract, validateTelemetrySamples } from "../telemetry.mjs";
import { ACCEPTANCE_SUITES, planAcceptance } from "../acceptance.mjs";
import { analyzeRun, GENERATOR_LIMITS } from "../analyze-run.mjs";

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

test("run analysis uses inclusive nearest-rank targets and ADR generator headroom checks", () => {
  const telemetrySamples = REQUIRED_TELEMETRY.flatMap((metric) => [0, 1000, 2000].map((timestamp_ms) => ({
    metric,
    timestamp_ms,
    value: metric === "load_host_cpu_percent" ? 80 : metric === "load_host_rss_bytes" ? GENERATOR_LIMITS.memory_peak_bytes : 1,
  })));
  const k6Points = [];
  for (let i = 0; i < 1000; i += 1) k6Points.push({ metric: "perf736_read_latency_ms", value: 2000, tags: { phase: "plateau" } });
  for (let i = 0; i < 500; i += 1) k6Points.push({ metric: "perf736_submit_latency_ms", value: 3000, tags: { phase: "plateau" } });
  for (let i = 0; i < 1100; i += 1) k6Points.push({ metric: "perf736_all_responses", value: 1, tags: { phase: "plateau" } });
  const pass = analyzeRun({ k6Points, telemetrySamples, startMs: 0, endMs: 3000 });
  assert.equal(pass.verdict, "PASS");
  assert.equal(pass.observations.read_p95_nearest_rank_ms, 2000);
  assert.equal(pass.observations.submit_p95_nearest_rank_ms, 3000);
  const fail = analyzeRun({ k6Points: [...k6Points, { metric: "perf736_dropped_actions", value: 1, tags: { phase: "plateau" } }], telemetrySamples, startMs: 0, endMs: 3000 });
  assert.equal(fail.criteria.no_dropped_actions, false);
  assert.equal(fail.verdict, "FAIL");
});

test("acceptance plan reuses existing paths and blocks full runtime by default", () => {
  assert.ok(ACCEPTANCE_SUITES["TV1-T01"].length > 0);
  const integration = planAcceptance(["TV1-T16"], () => true, {});
  assert.equal(integration[0].status, "BLOCKED");
  const components = planAcceptance(["TV1-T04"], () => true, {});
  assert.equal(components[0].status, "READY_COMPONENT");
  const missing = planAcceptance(["TV1-T04"], () => false, {});
  assert.equal(missing[0].status, "BLOCKED");
});
