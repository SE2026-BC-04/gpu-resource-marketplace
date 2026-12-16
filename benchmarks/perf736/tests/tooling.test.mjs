import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { K6_IMAGE, validateHostManifest } from "../campaign-plan.mjs";
import { mapWorkloadAction } from "../action-map.mjs";

test("PERF-736 role/action map covers every approved action and preserves its exact API request", () => {
  const client = {
    job_ids: ["client-job-1", "client-job-2"],
    signed_result_job_ids: ["signed-job-1", "signed-job-2"],
    submit_listings: [{ listing_id: "listing-1" }, { listing_id: "listing-2" }],
  };
  const worker = {
    worker_id: "worker-1",
    reserved_price_listings: [
      { listing_id: "price-listing-1", next_price: "13.50" },
      { listing_id: "price-listing-2", next_price: "14.25" },
    ],
  };
  const adminDispute = { review_targets: [{ kind: "dispute", job_id: "dispute-job-1" }] };
  const adminReputation = { review_targets: [{ kind: "reputation", worker_id: "worker-1" }] };
  const expected = {
    CLIENT: {
      browse_listings: ["GET", "/api/v1/gpu-listings?scope=marketplace&limit=20"],
      read_job: ["GET", "/api/v1/jobs/client-job-2"],
      read_signed_result: ["GET", "/api/v1/jobs/signed-job-2/signed-result"],
      submit_job: ["POST", "/api/v1/jobs", { listing_id: "listing-2", gpu_count: 2, duration_seconds: 5 }],
    },
    WORKER: {
      read_owned_listings: ["GET", "/api/v1/gpu-listings?scope=mine&limit=20"],
      read_assigned_jobs: ["GET", "/api/v1/jobs?scope=assigned&limit=20"],
      read_reputation: ["GET", "/api/v1/workers/worker-1/reputation"],
      edit_mock_price: ["PATCH", "/api/v1/gpu-listings/price-listing-2", { mock_price_per_hour: "14.25" }],
    },
    ADMIN: {
      read_dashboard: ["GET", "/api/v1/dashboard/admin"],
      read_all_jobs: ["GET", "/api/v1/jobs?scope=all&limit=20"],
      review_dispute_or_reputation: ["GET", "/api/v1/jobs/dispute-job-1/dispute"],
    },
  };
  const accounts = { CLIENT: client, WORKER: worker, ADMIN: adminDispute };

  for (const [role, actions] of Object.entries(ACTIONS)) {
    assert.deepEqual(Object.keys(expected[role]).sort(), actions.map(({ id }) => id).sort(), `${role} actions must stay complete`);
    for (const action of actions) {
      const submitValues = action.id === "submit_job" ? { gpu_count: 2, duration_seconds: 5 } : undefined;
      const request = mapWorkloadAction(role, action.id, accounts[role], { iterationIndex: 1, submitValues });
      assert.deepEqual([request.method, request.path, ...(request.body ? [request.body] : [])], expected[role][action.id]);
    }
  }

  assert.deepEqual(mapWorkloadAction("ADMIN", "review_dispute_or_reputation", adminReputation), {
    method: "GET",
    path: "/api/v1/workers/worker-1/reputation",
  });
});

test("PERF-736 action mapping rejects cross-role, unknown, and out-of-profile submission requests", () => {
  assert.throws(() => mapWorkloadAction("WORKER", "submit_job", {}), /not approved for this role/);
  assert.throws(() => mapWorkloadAction("CLIENT", "unmapped_action", {}), /not approved for this role/);
  assert.throws(() => mapWorkloadAction("CLIENT", "submit_job", { submit_listings: [{ listing_id: "listing-1" }] }), /bounded Job submission values/);
  assert.throws(() => mapWorkloadAction(
    "CLIENT",
    "submit_job",
    { submit_listings: [{ listing_id: "listing-1" }] },
    { submitValues: { gpu_count: 3, duration_seconds: 5 } },
  ), /bounded Job submission values/);
});

function validHostManifest(revision) {
  const image = (character) => "registry.example/service@sha256:" + character.repeat(64);
  return {
    schema: "perf736.host-manifest.v1",
    source_revision: revision,
    load_host: {
      identity: "generator",
      machine_id: "load-01",
      os_kernel: "Linux 6.8",
      cpu_model: "Load CPU",
      vcpus: 4,
      memory_gib: 8,
    },
    sut_host: {
      identity: "server",
      machine_id: "sut-01",
      os_kernel: "Linux 6.8",
      cpu_model: "SUT CPU",
      vcpus: 8,
      memory_gib: 16,
      ssd: true,
      no_competing_workloads: true,
    },
    runtime: {
      api: { execution_units: 2, version: "api-v1", db_pool_size: 10, db_max_overflow: 0 },
      manager: { processes: 1, poll_interval_seconds: 2, version: "manager-v1", db_pool_size: 10, db_max_overflow: 0 },
      simulator: { processes: 1, max_in_flight_attempts: 128, version: "simulator-v1" },
      postgres: { instances: 1, version: "PostgreSQL 16", settings_sha256: "c".repeat(64), max_connections: 100 },
    },
    network_time: {
      isolated_lan: true,
      identity: "test-lan-01",
      ntp_source: "time-source-01",
      rtt_ms: { min_ms: 0.1, p50_ms: 1, p95_ms: 2, max_ms: 5 },
      rtt_samples_sha256: "d".repeat(64),
    },
    container_limits: {
      api: { cpus: 2, memory_bytes: 1024 },
      manager: { cpus: 1, memory_bytes: 1024 },
      simulator: { cpus: 1, memory_bytes: 1024 },
      postgres: { cpus: 2, memory_bytes: 2048 },
    },
    configuration_sha256: "b".repeat(64),
    container_images: {
      api: image("1"),
      manager: image("2"),
      simulator: image("3"),
      postgres: image("4"),
      k6: K6_IMAGE,
    },
  };
}

test("LDCFG-04 requires exact ADR-007 hosts, runtime topology, limits, images, network, and time evidence", () => {
  const revision = "a".repeat(40);
  const manifest = validHostManifest(revision);
  validateHostManifest(manifest, revision);

  for (const change of [
    { source_revision: "main" },
    { load_host: { ...manifest.load_host, identity: manifest.sut_host.identity } },
    { load_host: { ...manifest.load_host, machine_id: manifest.sut_host.machine_id } },
    { load_host: { ...manifest.load_host, os_kernel: "" } },
    { sut_host: { ...manifest.sut_host, ssd: "true" } },
    { sut_host: { ...manifest.sut_host, no_competing_workloads: false } },
    { sut_host: { ...manifest.sut_host, memory_gib: 8 } },
    { runtime: { ...manifest.runtime, api: { ...manifest.runtime.api, execution_units: 1 } } },
    { runtime: { ...manifest.runtime, manager: { ...manifest.runtime.manager, poll_interval_seconds: 1 } } },
    { runtime: { ...manifest.runtime, simulator: { ...manifest.runtime.simulator, max_in_flight_attempts: 127 } } },
    { runtime: { ...manifest.runtime, postgres: { ...manifest.runtime.postgres, instances: 2 } } },
    { runtime: { ...manifest.runtime, postgres: { ...manifest.runtime.postgres, settings_sha256: "bad" } } },
    { runtime: { ...manifest.runtime, api: { ...manifest.runtime.api, db_pool_size: 0 } } },
    { container_limits: { ...manifest.container_limits, manager: { ...manifest.container_limits.manager, cpus: 0 } } },
    { container_images: { ...manifest.container_images, api: "latest" } },
    { container_images: { ...manifest.container_images, k6: "latest" } },
    { network_time: { ...manifest.network_time, isolated_lan: false } },
    { network_time: { ...manifest.network_time, ntp_source: "" } },
    { network_time: { ...manifest.network_time, rtt_ms: { min_ms: 3, p50_ms: 1, p95_ms: 2, max_ms: 5 } } },
    { network_time: { ...manifest.network_time, rtt_samples_sha256: "bad" } },
    { configuration_sha256: [manifest.configuration_sha256] },
  ]) {
    assert.throws(() => validateHostManifest({ ...manifest, ...change }, revision), TypeError);
  }
});
import { PROFILE, ACTIONS, cohortIdentity, deterministicUnit, selectAction, selectFixtureItem, scenarioOptions, validateAccountsManifest } from "../profile.mjs";
import { fixtureDirtyMarkerPath, processStartIdentity, validateFixtureAttestation } from "../fixture-provenance.mjs";
import { resolve } from "node:path";
import {
  buildFixturePlan,
  compareBaselinePreserved,
  fixtureGpuCountForOrdinal,
  fixtureDurationForOrdinal,
  gpuCountForBucket,
  durationForBucket,
  validateFixturePlan,
} from "../fixture-plan.mjs";
import { buildAccountsManifest } from "../accounts.mjs";
import { evaluateOracleReport, REQUIRED_CHECKS, compareSnapshotCounts } from "../correctness-oracle.mjs";
import { REQUIRED_TELEMETRY, validateTelemetryContract, validateTelemetrySamples } from "../telemetry.mjs";
import { ACCEPTANCE_SUITES, planAcceptance, summarizeJUnitXml } from "../acceptance.mjs";
import { analyzeRun, GENERATOR_LIMITS } from "../analyze-run.mjs";
import { buildResourceConstrainedProfile, CONTROLLED_STAGE_TARGETS, RESOURCE_CONSTRAINED_PROFILE, stageScenarioOptions, validateResourceConstrainedProfile } from "../resource-constrained-profile.mjs";
import { pinBenchmarkCandidate } from "../candidate-manifest.mjs";

const perf736Source = await readFile(new URL("../perf736.js", import.meta.url), "utf8");
const actionMapSource = await readFile(new URL("../action-map.mjs", import.meta.url), "utf8");

function constrainedHost(identity = "docker-host-local") {
  return {
    profile: RESOURCE_CONSTRAINED_PROFILE,
    sut_host_identity: identity,
    load_host_identity: identity,
    physical_cpu_model: "explicit test CPU",
    physical_logical_cpu_count: 12,
    physical_memory_bytes: 16 * 1024 ** 3,
    physical_available_memory_bytes: 8 * 1024 ** 3,
    docker_version: "29.10.1",
    docker_memory_limit_bytes: 8 * 1024 ** 3,
    docker_swap_limit_bytes: 8 * 1024 ** 3,
    docker_swap_used_bytes: 0,
    container_memory_limit_bytes: 8 * 1024 ** 3,
    container_memory_current_bytes: 1024 ** 3,
  };
}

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
  const reads = Object.values(ACTIONS).flat().filter((action) => action.kind === "read");
  for (let index = 0; index < 1500; index += 1) {
    const requestId = `request-${index}`;
    const timestamp_ms = startMs + (index % 600) * 1000;
    const operation = index < 1000 ? "read" : "submit";
    requests.push({ request_id: requestId, timestamp_ms, duration_ms: 100, operation, status: operation === "submit" ? 201 : 200 });
    k6Points.push({ metric: "perf736_all_responses", value: 1, timestamp_ms, tags: { phase: "plateau", request_id: requestId, operation: operation === "read" ? reads[index % reads.length].id : "submit_job" } });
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
    sourceRevision: "a".repeat(40),
    serverEvidence: { schema: "perf736.server-timing.v1", source_revision: "a".repeat(40), start_ms: startMs, end_ms: endMs, samples: requests },
    cohortEvidence: {
      schema: "perf736.role-cohort.v1",
      source_revision: "a".repeat(40),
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
  assert.deepEqual(Object.keys(scenarios), ["mixed"]);
  assert.equal(scenarios.mixed.stages[0].duration, "120s");
  assert.equal(scenarios.mixed.stages[0].target, 736);
  assert.equal(scenarios.mixed.stages[1].duration, "600s");
  assert.equal(scenarios.mixed.stages[1].target, 736);
});

test("global VU identities map uniquely and preserve the approved role split throughout the ramp", async () => {
  const scenarios = scenarioOptions();
  assert.deepEqual(Object.keys(scenarios), ["mixed"]);
  assert.equal(scenarios.mixed.stages[0].duration, "120s");
  assert.equal(scenarios.mixed.stages[0].target, 736);
  assert.equal(scenarios.mixed.stages[1].duration, "600s");
  assert.equal(scenarios.mixed.stages[1].target, 736);

  const identities = Array.from({ length: 736 }, (_, index) => cohortIdentity(index + 1));
  assert.match(perf736Source, /cohortIdentity\(exec\.vu\.idInTest\)/);
  assert.match(perf736Source, /export function runMixed\(\)/);
  const counts = Object.fromEntries(Object.keys(PROFILE.roles).map((role) => [role, 0]));
  const seen = Object.fromEntries(Object.keys(PROFILE.roles).map((role) => [role, new Set()]));
  for (let index = 0; index < identities.length; index += 1) {
    const identity = identities[index];
    counts[identity.role] += 1;
    assert.ok(!seen[identity.role].has(identity.index), `${identity.role} account index is reused`);
    seen[identity.role].add(identity.index);
    for (const [role, target] of Object.entries(PROFILE.roles)) {
      assert.ok(
        Math.abs(counts[role] - ((index + 1) * target) / 736) <= 1,
        `${role} prefix count deviates from the approved split at ${index + 1} VUs`,
      );
    }
  }
  assert.deepEqual(counts, PROFILE.roles);
  for (const [role, target] of Object.entries(PROFILE.roles)) {
    assert.deepEqual([...seen[role]].sort((left, right) => left - right), Array.from({ length: target }, (_, index) => index));
  }
  assert.throws(() => cohortIdentity(0));
  assert.throws(() => cohortIdentity(737));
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
  assert.match(perf736Source, /import\s*\{[^}]*\bmapWorkloadAction\b[^}]*\}\s*from\s*["']\.\/action-map\.mjs["']/s);
  assert.match(perf736Source, /iterationIndex:\s*exec\.vu\.iterationInScenario/);
  assert.match(actionMapSource, /selectFixtureItem\(items,\s*iterationIndex\)/);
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

test("queued fixture job dimensions use the ADR-007 accepted 80/15/5 and 50/30/20 weights", () => {
  const gpuBuckets = Array.from({ length: 100 }, (_, bucket) => gpuCountForBucket(bucket));
  const durationBuckets = Array.from({ length: 100 }, (_, bucket) => durationForBucket(bucket));
  assert.deepEqual(
    Object.fromEntries([1, 2, 4].map((count) => [count, gpuBuckets.filter((value) => value === count).length])),
    { 1: 80, 2: 15, 4: 5 },
  );
  assert.deepEqual(
    Object.fromEntries([2, 5, 10].map((seconds) => [seconds, durationBuckets.filter((value) => value === seconds).length])),
    { 2: 50, 5: 30, 10: 20 },
  );

  const plan = buildFixturePlan("SCA-1X", {
    sourceRevision: "a".repeat(40),
    fixtureEpochUtc: "2026-12-03T00:00:00.000Z",
  });
  assert.deepEqual(plan.queued_jobs.map((job, index) => job.gpu_count), plan.queued_jobs.map((_, index) => fixtureGpuCountForOrdinal(index)));
  assert.deepEqual(plan.queued_jobs.map((job, index) => job.duration_seconds), plan.queued_jobs.map((_, index) => fixtureDurationForOrdinal(index)));
  assert.deepEqual(
    Object.fromEntries([1, 2, 4].map((count) => [count, plan.queued_jobs.filter((job) => job.gpu_count === count).length])),
    { 1: 484, 2: 87, 4: 29 },
  );
  assert.deepEqual(
    Object.fromEntries([2, 5, 10].map((seconds) => [seconds, plan.queued_jobs.filter((job) => job.duration_seconds === seconds).length])),
    { 2: 291, 5: 187, 10: 122 },
  );
});

test("account manifest rejects wrong identity counts, duplicates, missing tokens and wrong dataset", () => {
  const accounts = Object.fromEntries(Object.entries(PROFILE.roles).map(([role, count]) => [role, Array.from({ length: count }, (_, i) => ({ profile_id: `00000000-0000-4000-8000-${String(i + 1).padStart(12, "0")}`, access_token: `test-only-account-token-${role}-${i}-not-a-credential` }))]));
  const valid = { schema: "perf736.accounts.v1", dataset: "SCA-1X", source_revision: "b".repeat(40), fixture_plan_sha256: "a".repeat(64), fixture_sha256: "c".repeat(64), fixture_attestation_sha256: "d".repeat(64), fixture_attestation_id: "fresh-fixture-launch", accounts };
  assert.equal(validateAccountsManifest(valid, "SCA-1X"), valid);
  assert.throws(() => validateAccountsManifest({ ...valid, dataset: "SCA-5X" }, "SCA-1X"), /mismatch/);
  assert.throws(() => validateAccountsManifest({ ...valid, accounts: { ...accounts, CLIENT: accounts.CLIENT.slice(1) } }, "SCA-1X"), /552 CLIENT/);
  assert.throws(() => validateAccountsManifest({ ...valid, fixture_attestation_sha256: undefined }, "SCA-1X"), /bind the fixture plan/);
});

test("account binding is identity-exact and retains only the fixture's authorized targets", () => {
  const plan = buildFixturePlan("SCA-1X", { sourceRevision: "a".repeat(40), fixtureEpochUtc: "2026-12-03T00:00:00.000Z" });
  const planned = {
    CLIENT: plan.client_accounts,
    WORKER: plan.workers.filter((worker) => worker.active_test_worker),
    ADMIN: plan.admin_accounts,
  };
  const urls = ["http://127.0.0.1:59188"];
  const attestation = {
    schema: "perf736.disposable-api-attestation.v2",
    state: "CLEAN",
    attestation_id: "fresh-fixture-launch",
    fixture_plan_sha256: plan.plan_sha256,
    fixture_snapshot_sha256: "b".repeat(64),
    dirty_marker: fixtureDirtyMarkerPath("f".repeat(64)),
    database_identity: { database_name: "gpu_marketplace_perf736_test_unit", server_instance_sha256: "c".repeat(64), database_lineage_sha256: "f".repeat(64) },
    replicas: [{ base_url: urls[0], pid: process.pid, process_start_identity: processStartIdentity(process.pid), database_instance_sha256: "c".repeat(64) }],
  };
  const actors = {
    schema: "perf736.actor-tokens.v1",
    source_revision: plan.source_revision,
    fixture_plan_sha256: plan.plan_sha256,
    fixture_sha256: "b".repeat(64),
    fixture_attestation_sha256: "d".repeat(64),
    fixture_attestation_id: attestation.attestation_id,
    fixture_discard_required: false,
    workload_mutation_smoke: null,
    api_replica_urls: urls,
    accounts: Object.fromEntries(Object.entries(planned).map(([role, rows]) => [role, rows.map((row) => ({
      profile_id: row.user_id,
      access_token: `test-only-token-${row.user_id}-not-a-credential`,
      ...(role === "ADMIN" ? { review_targets: [{ kind: "reputation", worker_id: plan.workers[0].id }, { kind: "dispute", job_id: plan.terminal_jobs[0].id }] } : {}),
    }))])),
  };
  const provenance = { attestation, attestationSha256: "d".repeat(64), dirtyMarkerExists: false };
  const manifest = buildAccountsManifest(plan, actors, "b".repeat(64), provenance);
  assert.deepEqual(Object.fromEntries(Object.entries(manifest.accounts).map(([role, rows]) => [role, rows.length])), PROFILE.roles);
  assert.ok(manifest.accounts.CLIENT.every((account) => account.signed_result_job_ids.length > 0));
  assert.ok(manifest.accounts.WORKER.every((account) => account.reserved_price_listings.length === 1));
  assert.deepEqual(manifest.accounts.ADMIN[0].review_targets.map((target) => target.kind), ["reputation", "dispute"]);
  assert.throws(() => buildAccountsManifest(plan, { ...actors, accounts: { ...actors.accounts, ADMIN: [] } }, "b".repeat(64), provenance), /count differ/);
  assert.throws(() => buildAccountsManifest(plan, actors, "bad-hash", provenance), /SHA-256/);
  assert.throws(() => buildAccountsManifest(plan, { ...actors, fixture_discard_required: true }, "b".repeat(64), provenance), /stale, mutated/);
  assert.throws(() => buildAccountsManifest(plan, { ...actors, api_replica_urls: ["http://127.0.0.1:59189"] }, "b".repeat(64), provenance), /replica targets/);
  assert.throws(() => buildAccountsManifest(plan, actors, "b".repeat(64), { ...provenance, dirtyMarkerExists: true }), /mutation-attempt marker/);
  assert.throws(() => validateFixtureAttestation({ ...attestation, fixture_snapshot_sha256: "e".repeat(64) }, { planSha256: plan.plan_sha256, fixtureSha256: "b".repeat(64), attestationSha256: "d".repeat(64), dirtyMarkerExists: false }), /snapshot/);
  assert.throws(() => validateFixtureAttestation({ ...attestation, dirty_marker: resolve("wrong-fixture.dirty") }, { planSha256: plan.plan_sha256, fixtureSha256: "b".repeat(64), attestationSha256: "d".repeat(64), dirtyMarkerExists: false }), /database lineage/);
  const [processPlatform] = attestation.replicas[0].process_start_identity.split(":");
  assert.throws(() => validateFixtureAttestation({ ...attestation, replicas: [{ ...attestation.replicas[0], process_start_identity: processPlatform + ":0" }] }, { planSha256: plan.plan_sha256, fixtureSha256: "b".repeat(64), attestationSha256: "d".repeat(64), dirtyMarkerExists: false }), /process generation/);
  const tampered = structuredClone(plan);
  tampered.listings[0].worker_id = tampered.workers[1].id;
  assert.throws(() => buildAccountsManifest(tampered, actors, "b".repeat(64), provenance), /fixture plan/);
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
  assert.equal(diagnostic.criteria.read_p95, false);
  assert.equal(diagnostic.criteria.submit_p95, false);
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

test("a 600-second unaligned window accepts exactly its in-window UTC-second cohort and telemetry", () => {
  const evidence = completeRunEvidence();
  const originalStart = evidence.startMs;
  evidence.startMs = originalStart + 500;
  evidence.endMs = evidence.startMs + 600_000;
  const firstSample = Math.ceil(evidence.startMs / 1000) * 1000;
  for (const sample of evidence.telemetrySamples) sample.timestamp_ms = firstSample + (sample.timestamp_ms - originalStart);
  for (const point of evidence.k6Points) point.timestamp_ms = firstSample + (point.timestamp_ms - originalStart);
  for (const sample of evidence.serverEvidence.samples) sample.timestamp_ms = firstSample + (sample.timestamp_ms - originalStart);
  evidence.serverEvidence.start_ms = evidence.startMs;
  evidence.serverEvidence.end_ms = evidence.endMs;
  evidence.cohortEvidence.start_ms = evidence.startMs;
  evidence.cohortEvidence.end_ms = evidence.endMs;
  for (const [index, sample] of evidence.cohortEvidence.samples.entries()) sample.timestamp_ms = firstSample + index * 1000;
  const report = analyzeRun(evidence);
  assert.equal(report.plateau.duration_seconds, 600);
  assert.deepEqual(report.blocking_reasons, ["B9 integrated verification is required before PERF-736 acceptance"]);
  assert.equal(report.verdict, "BLOCKED");
});

test("valid measurements report a measured SUT target miss as FAIL even while B9 remains a gate", () => {
  const latencyMiss = completeRunEvidence();
  for (const row of latencyMiss.serverEvidence.samples) {
    if (row.operation === "read") row.duration_ms = GENERATOR_LIMITS.read_p95_ms + 1;
  }
  const latencyReport = analyzeRun(latencyMiss);
  assert.equal(latencyReport.criteria.read_p95, false);
  assert.equal(latencyReport.verdict, "FAIL");
  assert.ok(latencyReport.blocking_reasons.some((reason) => /read p95/i.test(reason)));

  const errorRateMiss = completeRunEvidence();
  errorRateMiss.k6Points.push({
    metric: "perf736_unexpected_5xx",
    value: 15,
    timestamp_ms: errorRateMiss.startMs + 1,
    tags: { phase: "plateau" },
  });
  const errorRateReport = analyzeRun(errorRateMiss);
  assert.equal(errorRateReport.criteria.unexpected_5xx, false);
  assert.equal(errorRateReport.verdict, "FAIL");
  assert.ok(errorRateReport.blocking_reasons.some((reason) => /5xx/i.test(reason)));
});

test("acceptance plan reuses existing paths and blocks full runtime by default", () => {
  assert.ok(ACCEPTANCE_SUITES["TV1-T01"].length > 0);
  const integration = planAcceptance(["TV1-T16"], () => true, {});
  assert.equal(integration[0].status, "BLOCKED");
  const components = planAcceptance(["TV1-T04"], () => true, {});
  assert.equal(components[0].status, "READY_COMPONENT");
  const missing = planAcceptance(["TV1-T04"], () => false, {});
  assert.equal(missing[0].status, "BLOCKED");
  const purge = planAcceptance(["RETENTION-PURGE"], () => true, {});
  assert.equal(purge[0].status, "READY_COMPONENT");
  assert.equal(purge[0].phase2_acceptance, "BLOCKED");
  assert.deepEqual(purge[0].paths, [
    "backend/tests/test_job_purge_migration_postgres.py",
    "backend/tests/test_job_purge_postgres.py",
    "backend/tests/test_purge_hold_order_postgres.py",
  ]);
  const missingPurge = planAcceptance(
    ["RETENTION-PURGE"],
    (path) => path !== "backend/tests/test_job_purge_postgres.py",
    {},
  );
  assert.equal(missingPurge[0].status, "BLOCKED");
  assert.deepEqual(missingPurge[0].paths, ["backend/tests/test_job_purge_postgres.py"]);
  for (const id of ["TV1-T16", "D-19", "RETENTION-PURGE", "GATE-B"]) {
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

test("request correlation does not add per-request tags to every k6 metric", () => {
  const metricTags = perf736Source.match(/const tags = \{([\s\S]*?)\};/)?.[1];
  assert.ok(metricTags, "shared metric tags are defined");
  assert.doesNotMatch(metricTags, /request_id/);
  assert.match(perf736Source, /const responseTags = \{\s*\.\.\.tags,\s*request_id:\s*requestId\s*\};/);
  assert.match(perf736Source, /allResponses\.add\(1,\s*responseTags\)/);
  assert.match(perf736Source, /const params = \{ headers: \{\s*\.\.\.jsonHeaders\(account, action\.id\),\s*["']X-Perf736-Request-Id["']:\s*requestId,[\s\S]*?\}, tags \};/);
});

test("server timings reject negative durations and expose server percentiles", () => {
  const evidence = completeRunEvidence();
  evidence.serverEvidence.samples[0].duration_ms = -1;
  const invalid = analyzeRun(evidence);
  assert.ok(invalid.blocking_reasons.includes("server timing evidence is not exact-window and request-linked"));
  evidence.serverEvidence.samples[0].duration_ms = 100;
  const valid = analyzeRun(evidence);
  assert.equal(valid.observations.server_read_p95_nearest_rank_ms, 100);
  assert.equal(valid.observations.server_submit_p95_nearest_rank_ms, 100);
});

test("analysis CLI accepts explicit server and cohort evidence files", async () => {
  const source = await readFile(new URL("../analyze-run.mjs", import.meta.url), "utf8");
  assert.match(source, /arg\("server-evidence"\)/);
  assert.match(source, /arg\("cohort-evidence"\)/);
});

test("analysis CLI consumes actual linked evidence and keeps B9 blocked", async () => {
  const { mkdtemp, writeFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { spawnSync } = await import("node:child_process");
  const dir = await mkdtemp(join(tmpdir(), "perf736-cli-"));
  try {
    const e = completeRunEvidence();
    const path = (name) => join(dir, name);
    const lines = (items) => items.map(JSON.stringify).join("\n");
    await writeFile(path("k6.jsonl"), lines(e.k6Points.map((p) => ({ type: "Point", metric: p.metric, data: { time: new Date(p.timestamp_ms).toISOString(), value: p.value, tags: p.tags } }))));
    await writeFile(path("telemetry.jsonl"), lines(e.telemetrySamples));
    await writeFile(path("server.json"), JSON.stringify(e.serverEvidence));
    await writeFile(path("cohort.json"), JSON.stringify(e.cohortEvidence));
    const cli = new URL("../analyze-run.mjs", import.meta.url);
    const args = [cli.pathname.replace(/^\/(\w:)/, "$1"), `--k6-raw=${path("k6.jsonl")}`, `--telemetry=${path("telemetry.jsonl")}`, `--plateau-start-ms=${e.startMs}`, `--plateau-end-ms=${e.endMs}`, `--server-evidence=${path("server.json")}`, `--cohort-evidence=${path("cohort.json")}`, `--source-revision=${e.sourceRevision}`, `--output=${path("report.json")}`];
    const result = spawnSync(process.execPath, args, { encoding: "utf8" });
    assert.equal(result.status, 2, result.stderr);
    const report = JSON.parse(await readFile(path("report.json"), "utf8"));
    assert.deepEqual(report.blocking_reasons, ["B9 integrated verification is required before PERF-736 acceptance"]);
    assert.equal(report.observations.server_read_p95_nearest_rank_ms, 100);
    const noOverwrite = spawnSync(process.execPath, args, { encoding: "utf8" });
    assert.notEqual(noOverwrite.status, 0);
    assert.match(noOverwrite.stderr, /EEXIST/);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("server evidence must agree with each k6 operation identity", () => {
  const e = completeRunEvidence();
  e.k6Points.filter((p) => p.metric === "perf736_all_responses").forEach((p, i) => { p.tags.operation = i < 1000 ? "browse_listings" : "submit_job"; });
  e.serverEvidence.samples[0].operation = "submit";
  assert.ok(analyzeRun(e).blocking_reasons.includes("server timing evidence is not exact-window and request-linked"));
});

test("campaign source provenance rejects any tracked or untracked worktree changes", async () => {
  const { requireCleanSource } = await import("../campaign-plan.mjs");
  assert.doesNotThrow(() => requireCleanSource(""));
  assert.throws(() => requireCleanSource(" M benchmarks/perf736/perf736.js\n"), /clean/);
  assert.throws(() => requireCleanSource("?? extra-file\n"), /clean/);
  assert.throws(() => requireCleanSource(null), /clean/);
});

test("telemetry requires exactly one observation per second without duplicates or gaps", () => {
  const rows = REQUIRED_TELEMETRY.flatMap((metric) => [0, 1000, 2000].map((timestamp_ms) => ({ metric, timestamp_ms, value: 1 })));
  assert.doesNotThrow(() => validateTelemetrySamples(rows, { startMs: 0, endMs: 3000 }));
  assert.throws(() => validateTelemetrySamples([...rows, rows[0]], { startMs: 0, endMs: 3000 }), /duplicate|exact/);
  assert.throws(() => validateTelemetrySamples(rows.filter((row) => !(row.metric === REQUIRED_TELEMETRY[0] && row.timestamp_ms === 1000)), { startMs: 0, endMs: 3000 }), /gap|exact/);
});

test("telemetry accepts the complete UTC-second grid inside an unaligned exact window", () => {
  const startMs = 100_500, endMs = 103_500;
  const rows = REQUIRED_TELEMETRY.flatMap((metric) => [101_000, 102_000, 103_000].map((timestamp_ms) => ({ metric, timestamp_ms, value: 1 })));
  assert.doesNotThrow(() => validateTelemetrySamples(rows, { startMs, endMs }));
  assert.throws(() => validateTelemetrySamples(rows.filter((row) => !(row.metric === REQUIRED_TELEMETRY[0] && row.timestamp_ms === 102_000)), { startMs, endMs }), /gap|exact/);
  assert.throws(() => validateTelemetrySamples(rows.map((row, index) => index ? row : { ...row, timestamp_ms: 101_500 }), { startMs, endMs }), /grid|gap|exact/);
});

test("telemetry collector queries and records UTC-second samples for an unaligned window", async () => {
  const { createServer } = await import("node:http");
  const { mkdtemp, writeFile, readFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { spawn } = await import("node:child_process");
  const { fileURLToPath } = await import("node:url");
  const queries = [];
  const server = createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    queries.push({ query: url.searchParams.get("query"), start: url.searchParams.get("start"), end: url.searchParams.get("end"), step: url.searchParams.get("step") });
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ status: "success", data: { resultType: "matrix", result: [{ values: [[1, "10"], [2, "20"], [3, "30"]] }] } }));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const dir = await mkdtemp(join(tmpdir(), "telemetry-test-"));
  try {
    const contract = join(dir, "contract.json"), output = join(dir, "out.jsonl");
    await writeFile(contract, JSON.stringify({ schema: "perf736.telemetry-contract.v1", source_revision: "a".repeat(40), queries: Object.fromEntries(REQUIRED_TELEMETRY.map((metric) => [metric, `query:${metric}`])) }));
    const args = [fileURLToPath(new URL("../collect-telemetry.mjs", import.meta.url)), `--contract=${contract}`, `--output=${output}`, "--plateau-start-ms=500", "--plateau-end-ms=3500"];
    const exitCode = await new Promise((resolve, reject) => {
      const child = spawn(process.execPath, args, { env: { ...process.env, PERF736_PROMETHEUS_URL: `http://127.0.0.1:${server.address().port}` }, stdio: "ignore" });
      child.on("error", reject); child.on("exit", resolve);
    });
    assert.equal(exitCode, 0);
    assert.equal(queries.length, REQUIRED_TELEMETRY.length);
    for (const [index, metric] of REQUIRED_TELEMETRY.entries()) {
      assert.deepEqual(queries[index], { query: `query:${metric}`, start: "1", end: "3", step: "1" });
    }
    const samples = (await readFile(output, "utf8")).trim().split(/\r?\n/).map(JSON.parse);
    assert.equal(samples.length, REQUIRED_TELEMETRY.length * 3);
    assert.deepEqual(samples.slice(0, 3).map((sample) => sample.timestamp_ms), [1000, 2000, 3000]);
    assert.doesNotThrow(() => validateTelemetrySamples(samples, { startMs: 500, endMs: 3500 }));
  } finally {
    await new Promise((resolve) => server.close(resolve));
    await rm(dir, { recursive: true, force: true });
  }
});

test("cohort evidence uses observed per-role values and rejects missing or duplicate seconds", async () => {
  const { buildCohortEvidence } = await import("../cohort.mjs");
  const samples = ["CLIENT", "WORKER", "ADMIN"].flatMap((role, i) => [0, 1000].map((timestamp_ms) => ({ role, timestamp_ms, value: i + 1 })));
  const evidence = buildCohortEvidence(samples, 0, 2000);
  assert.deepEqual(evidence.samples, [{ timestamp_ms: 0, CLIENT: 1, WORKER: 2, ADMIN: 3 }, { timestamp_ms: 1000, CLIENT: 1, WORKER: 2, ADMIN: 3 }]);
  const unaligned = ["CLIENT", "WORKER", "ADMIN"].flatMap((role, i) => [1000, 2000].map((timestamp_ms) => ({ role, timestamp_ms, value: i + 1 })));
  assert.deepEqual(buildCohortEvidence(unaligned, 500, 2500).samples, [
    { timestamp_ms: 1000, CLIENT: 1, WORKER: 2, ADMIN: 3 },
    { timestamp_ms: 2000, CLIENT: 1, WORKER: 2, ADMIN: 3 },
  ]);
  assert.throws(() => buildCohortEvidence(samples.slice(1), 0, 2000), /cohort/);
  assert.throws(() => buildCohortEvidence([...samples, samples[0]], 0, 2000), /cohort/);
  assert.throws(() => buildCohortEvidence(samples.map((s, i) => i ? s : { ...s, value: 1.5 }), 0, 2000), /cohort/);
});

test("cohort collector queries each role and writes observed evidence without overwriting", async () => {
  const { createServer } = await import("node:http");
  const { mkdtemp, writeFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { spawn } = await import("node:child_process");
  const { fileURLToPath } = await import("node:url");
  const queries = [];
  const server = createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    queries.push({ query: url.searchParams.get("query"), start: url.searchParams.get("start"), end: url.searchParams.get("end") });
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ status: "success", data: { resultType: "matrix", result: [{ values: [[1, "7"], [2, "8"]] }] } }));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const dir = await mkdtemp(join(tmpdir(), "cohort-test-"));
  try {
    const contract = join(dir, "contract.json"), output = join(dir, "out.json");
    await writeFile(contract, JSON.stringify({ schema: "perf736.cohort-contract.v1", source_revision: "a".repeat(40), queries: { CLIENT: "client_query", WORKER: "worker_query", ADMIN: "admin_query" } }));
    const args = [fileURLToPath(new URL("../collect-cohort.mjs", import.meta.url)), `--contract=${contract}`, `--output=${output}`, "--plateau-start-ms=500", "--plateau-end-ms=2500"];
    const run = () => new Promise((resolve, reject) => {
      const child = spawn(process.execPath, args, { env: { ...process.env, PERF736_PROMETHEUS_URL: `http://127.0.0.1:${server.address().port}` }, stdio: "ignore" });
      child.on("error", reject); child.on("exit", resolve);
    });
    assert.equal(await run(), 0);
    assert.deepEqual(queries, [
      { query: "client_query", start: "1", end: "2" },
      { query: "worker_query", start: "1", end: "2" },
      { query: "admin_query", start: "1", end: "2" },
    ]);
    const evidence = JSON.parse(await readFile(output, "utf8"));
    assert.deepEqual(evidence.samples, [{ timestamp_ms: 1000, CLIENT: 7, WORKER: 7, ADMIN: 7 }, { timestamp_ms: 2000, CLIENT: 8, WORKER: 8, ADMIN: 8 }]);
    assert.notEqual(await run(), 0);
  } finally {
    await new Promise((resolve) => server.close(resolve));
    await rm(dir, { recursive: true, force: true });
  }
});

test("performance criteria use server timing and never pass with missing server evidence", () => {
  const evidence = completeRunEvidence();
  evidence.serverEvidence.samples.filter((r) => r.operation === "read").forEach((r) => { r.duration_ms = 2500; });
  const slowServer = analyzeRun(evidence);
  assert.equal(slowServer.criteria.read_p95, false);
  assert.equal(slowServer.observations.server_read_p95_nearest_rank_ms, 2500);
  const noServer = analyzeRun({ ...evidence, serverEvidence: null });
  assert.equal(noServer.criteria.read_sample_count, false);
  assert.equal(noServer.criteria.read_p95, false);
  assert.equal(noServer.criteria.submit_sample_count, false);
  assert.equal(noServer.criteria.submit_p95, false);
});

test("server read endpoint coverage cannot be inferred from a single action", () => {
  const e = completeRunEvidence();
  e.k6Points.filter((point) => point.metric === "perf736_all_responses" && point.tags.operation !== "submit_job").forEach((point) => { point.tags.operation = "browse_listings"; });
  const report = analyzeRun(e);
  assert.ok(report.blocking_reasons.includes("successful server evidence does not cover every required read action"));
});

test("two API timing streams merge only with identical windows and unique requests", async () => {
  const { mergeServerEvidence } = await import("../merge-server.mjs");
  const stream = (id) => ({ schema: "perf736.server-timing.v1", start_ms: 0, end_ms: 1000, source_revision: "a".repeat(40), api_unit: `unit-${id}`, samples: [{ request_id: id, timestamp_ms: 10, duration_ms: 1, operation: "read", status: 200 }] });
  assert.deepEqual(mergeServerEvidence([stream("a"), stream("b")]).samples.map((s) => s.request_id), ["a", "b"]);
  assert.throws(() => mergeServerEvidence([stream("a"), { ...stream("a"), api_unit: "unit-other" }]), /duplicate/);
  assert.throws(() => mergeServerEvidence([stream("a"), { ...stream("b"), end_ms: 2000 }]), /window/);
  assert.throws(() => mergeServerEvidence([stream("a")]), /two/);
});

test("server streams require distinct units with identical source revision", async () => {
  const { mergeServerEvidence } = await import("../merge-server.mjs");
  const stream = (unit, revision = "a".repeat(40)) => ({ schema: "perf736.server-timing.v1", start_ms: 0, end_ms: 1000, source_revision: revision, api_unit: unit, samples: [] });
  assert.equal(mergeServerEvidence([stream("api-1"), stream("api-2")]).source_revision, "a".repeat(40));
  assert.throws(() => mergeServerEvidence([stream("api-1"), stream("api-1")]), /unit/);
  assert.throws(() => mergeServerEvidence([stream("api-1"), stream("api-2", "b".repeat(40))]), /revision/);
  assert.throws(() => mergeServerEvidence([stream("api-1"), { ...stream("api-2"), source_revision: undefined }]), /revision/);
});

test("analysis fails closed when candidate, server and cohort revisions disagree", () => {
  const e = completeRunEvidence();
  e.sourceRevision = "a".repeat(40);
  e.serverEvidence.source_revision = "a".repeat(40);
  e.cohortEvidence.source_revision = "b".repeat(40);
  assert.ok(analyzeRun(e).blocking_reasons.includes("candidate, server and cohort source revisions must match"));
});

test("fixture plan integrity rejects altered graph and digest before account binding", async () => {
  const plan = buildFixturePlan("SCA-1X", { sourceRevision: "a".repeat(40), fixtureEpochUtc: "2026-12-03T00:00:00Z" });
  assert.doesNotThrow(() => validateFixturePlan(plan));
  const changed = structuredClone(plan);
  changed.listings[0].worker_id = changed.workers[1].id;
  assert.throws(() => validateFixturePlan(changed), /fixture plan/);
  const changedDigest = { ...plan, plan_sha256: "0".repeat(64) };
  assert.throws(() => validateFixturePlan(changedDigest), /fixture plan/);
});

test("Simulator PERF-736 identity manifest is the exact active Worker projection of a validated plan", async () => {
  const manifest = JSON.parse(await readFile(new URL(
    "../../../docs/development/handoffs/phase2/manifests/perf736-active-test-workers.test-profile.json",
    import.meta.url,
  ), "utf8"));
  const plan = buildFixturePlan(manifest.dataset, {
    sourceRevision: manifest.source_revision,
    fixtureEpochUtc: manifest.fixture_epoch_utc,
  });
  validateFixturePlan(plan);
  const expected = plan.workers
    .filter((worker) => worker.active_test_worker === true)
    .map((worker) => worker.id);

  assert.equal(manifest.schema, "perf736.active-test-workers.v1");
  assert.equal(manifest.fixture_plan_sha256, plan.plan_sha256);
  assert.equal(expected.length, 147);
  assert.deepEqual(manifest.worker_ids, expected);
});

test("paired datasets require correct sizes and the same exact source revision", () => {
  const args = { sourceRevision: "a".repeat(40), fixtureEpochUtc: "2026-12-03T00:00:00Z" };
  const one = buildFixturePlan("SCA-1X", args);
  const five = buildFixturePlan("SCA-5X", args);
  assert.equal(compareBaselinePreserved(one, five), true);
  assert.equal(one.listings.filter(({ status }) => status === "ACTIVE").length, 600);
  assert.equal(five.listings.filter(({ status }) => status === "ACTIVE").length, 3000);
  assert.equal(one.listings.every(({ status }) => status === "ACTIVE"), true);
  assert.equal(five.listings.every(({ status }) => status === "ACTIVE"), true);
  assert.equal(compareBaselinePreserved(one, { ...five, source_revision: "b".repeat(40) }), false);
  assert.equal(compareBaselinePreserved(one, one), false);
});

test("resource-constrained profile is explicitly non-normative and pins exact source and measured host", () => {
  const profile = buildResourceConstrainedProfile({
    sourceRevision: "a".repeat(40), sourceTree: "b".repeat(40), dataset: "SCA-1X",
    fixtureSha256: "c".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00.000Z",
    rampSeconds: 120, holdSeconds: 600,
    hostObservation: constrainedHost(),
  });
  assert.equal(profile.classification, "RESOURCE_CONSTRAINED_BENCHMARK");
  assert.equal(profile.normative_acceptance, "NOT_EVALUATED");
  assert.deepEqual(profile.stage_policy.targets_vus, [50, 100, 200, 400, 736]);
  assert.equal(profile.measured_profile.read_p95_ms, PROFILE.targets.readP95Ms);
  assert.equal(profile.measured_profile.submit_p95_ms, PROFILE.targets.submitP95Ms);
  assert.equal(profile.measured_profile.unexpected_5xx_rate, PROFILE.targets.unexpected5xxRate);
  assert.equal(validateResourceConstrainedProfile(profile), profile);
  for (const change of [
    { source_revision: ["a".repeat(40)] },
    { source_tree: "main" },
    { fixture_sha256: "" },
    { fixture_epoch_utc: "invalid" },
    { stage_policy: { ...profile.stage_policy, ramp_seconds: 0 } },
    { stage_policy: { ...profile.stage_policy, hold_seconds: -1 } },
    { measured_profile: { ...profile.measured_profile, ramp_seconds: 1 } },
    { measured_profile: { ...profile.measured_profile, plateau_seconds: 1 } },
  ]) {
    assert.throws(() => stageScenarioOptions({ ...profile, ...change }, 50), TypeError);
  }
});

test("resource-constrained profile preserves unavailable swap measurements as null", () => {
  const host = constrainedHost("native-linux-without-swap-metrics");
  host.docker_swap_limit_bytes = null;
  host.docker_swap_used_bytes = null;
  const profile = buildResourceConstrainedProfile({
    sourceRevision: "8".repeat(40), sourceTree: "9".repeat(40), dataset: "SCA-1X",
    fixtureSha256: "a".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 30, holdSeconds: 60,
    hostObservation: host,
  });
  assert.equal(profile.host_observation.docker_swap_limit_bytes, null);
  assert.equal(profile.host_observation.docker_swap_used_bytes, null);
  assert.equal(validateResourceConstrainedProfile(profile), profile);
  assert.doesNotThrow(() => stageScenarioOptions(profile, 50));

  for (const [limit, used] of [[null, 0], [null, 128], [1024, null]]) {
    const partiallyAvailable = { ...host, docker_swap_limit_bytes: limit, docker_swap_used_bytes: used };
    const partialProfile = buildResourceConstrainedProfile({
      sourceRevision: "8".repeat(40), sourceTree: "9".repeat(40), dataset: "SCA-1X",
      fixtureSha256: "a".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 30, holdSeconds: 60,
      hostObservation: partiallyAvailable,
    });
    assert.equal(validateResourceConstrainedProfile(partialProfile), partialProfile);
  }

  for (const invalidHost of [
    { ...host, docker_swap_limit_bytes: -1 },
    { ...host, docker_swap_used_bytes: 1.5 },
    { ...host, docker_swap_limit_bytes: 10, docker_swap_used_bytes: 11 },
  ]) {
    assert.throws(() => buildResourceConstrainedProfile({
      sourceRevision: "8".repeat(40), sourceTree: "9".repeat(40), dataset: "SCA-1X",
      fixtureSha256: "a".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 30, holdSeconds: 60,
      hostObservation: invalidHost,
    }), /complete measured resource observation/);
  }
});

test("resource-constrained stages preserve the approved sequence and thresholds", () => {
  const profile = buildResourceConstrainedProfile({
    sourceRevision: "d".repeat(40), sourceTree: "e".repeat(40), dataset: "SCA-1X",
    fixtureSha256: "f".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 30, holdSeconds: 60,
    hostObservation: constrainedHost("same"),
  });
  assert.deepEqual(CONTROLLED_STAGE_TARGETS, [50, 100, 200, 400, 736]);
  for (const target of CONTROLLED_STAGE_TARGETS) {
    const options = stageScenarioOptions(profile, target);
    assert.deepEqual(options.scenarios.mixed.stages.map(({ target: vus }) => vus), [target, target]);
    assert.deepEqual(options.thresholds.perf736_read_latency_ms, [`p(95)<=${PROFILE.targets.readP95Ms}`]);
    assert.deepEqual(options.thresholds.perf736_submit_latency_ms, [`p(95)<=${PROFILE.targets.submitP95Ms}`]);
    assert.deepEqual(options.thresholds.perf736_unexpected_5xx, [`rate<${PROFILE.targets.unexpected5xxRate}`]);
  }
  assert.throws(() => stageScenarioOptions(profile, 300), /approved ramp sequence/);
});

test("resource-constrained classification rejects separated hosts or normative reclassification", () => {
  const valid = buildResourceConstrainedProfile({
    sourceRevision: "1".repeat(40), sourceTree: "2".repeat(40), dataset: "SCA-1X",
    fixtureSha256: "3".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 1, holdSeconds: 1,
    hostObservation: constrainedHost("same"),
  });
  assert.throws(() => validateResourceConstrainedProfile({ ...valid, host_observation: { ...valid.host_observation, load_host_identity: "separate" } }), /shared host/);
  assert.throws(() => validateResourceConstrainedProfile({ ...valid, normative_acceptance: "ACCEPTED" }), /incomplete or misclassified/);
  assert.throws(() => validateResourceConstrainedProfile({ ...valid, measured_profile: { ...valid.measured_profile, read_p95_ms: 1 } }), /retain normative/);
  const missing = constrainedHost("same");
  delete missing.physical_available_memory_bytes;
  assert.throws(() => buildResourceConstrainedProfile({
    sourceRevision: "1".repeat(40), sourceTree: "2".repeat(40), dataset: "SCA-1X",
    fixtureSha256: "3".repeat(64), fixtureEpochUtc: "2026-12-10T00:00:00Z", rampSeconds: 1, holdSeconds: 1,
    hostObservation: missing,
  }), /complete measured resource observation/);
});

test("resource-constrained profile CLI writes a separate exact-source non-normative manifest", async () => {
  const { mkdtemp, writeFile, readFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { spawnSync } = await import("node:child_process");
  const { fileURLToPath } = await import("node:url");
  const dir = await mkdtemp(join(tmpdir(), "perf736-constrained-profile-"));
  try {
    const hostPath = join(dir, "host.json");
    const outputPath = join(dir, "resource-constrained-profile.json");
    const host = constrainedHost("measured-shared-host");
    host.docker_swap_limit_bytes = null;
    host.docker_swap_used_bytes = null;
    await writeFile(hostPath, JSON.stringify(host), { flag: "wx" });
    const cli = fileURLToPath(new URL("../build-resource-constrained-profile.mjs", import.meta.url));
    const result = spawnSync(process.execPath, [
      cli,
      `--source-revision=${"a".repeat(40)}`,
      `--source-tree=${"b".repeat(40)}`,
      "--dataset=SCA-1X",
      `--fixture-sha256=${"c".repeat(64)}`,
      "--fixture-epoch-utc=2026-12-10T00:00:00Z",
      "--ramp-seconds=30",
      "--hold-seconds=60",
      `--host-observation=${hostPath}`,
      `--output=${outputPath}`,
    ], { encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    const profile = JSON.parse(await readFile(outputPath, "utf8"));
    assert.equal(profile.classification, RESOURCE_CONSTRAINED_PROFILE);
    assert.equal(profile.normative_acceptance, "NOT_EVALUATED");
    assert.equal(profile.source_revision, "a".repeat(40));
    assert.equal(profile.source_tree, "b".repeat(40));
    assert.equal(profile.host_observation.docker_swap_limit_bytes, null);
    assert.equal(profile.host_observation.docker_swap_used_bytes, null);
    assert.deepEqual(profile.stage_policy.targets_vus, [50, 100, 200, 400, 736]);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("exact-source candidate pin preserves only the existing BENCHMARK_CANDIDATE parameter values", async () => {
  const template = JSON.parse(await readFile(new URL("../../../docs/development/handoffs/phase2/manifests/benchmark_candidate.example.json", import.meta.url), "utf8"));
  const pinned = pinBenchmarkCandidate(template, { sourceRevision: "a".repeat(40), sourceTree: "b".repeat(40) });
  assert.equal(pinned.profile, "BENCHMARK_CANDIDATE");
  assert.equal(pinned.source_revision, "a".repeat(40));
  assert.equal(pinned.source_tree, "b".repeat(40));
  assert.deepEqual(pinned.parameters, template.parameters);
  assert.throws(() => pinBenchmarkCandidate(template, { sourceRevision: "bad", sourceTree: "b".repeat(40) }), /exact source/);
});
