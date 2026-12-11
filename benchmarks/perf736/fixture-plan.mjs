import { createHash } from "node:crypto";
import { PROFILE } from "./profile.mjs";

function hash32(text, salt) {
  let value = (0x811c9dc5 ^ salt) >>> 0;
  for (let i = 0; i < text.length; i += 1) {
    value ^= text.charCodeAt(i);
    value = Math.imul(value, 0x01000193) >>> 0;
  }
  return value.toString(16).padStart(8, "0");
}

export function fixtureId(kind, ordinal, seed = PROFILE.seed) {
  const source = `${seed}|${kind}|${ordinal}`;
  const hex = [0, 1, 2, 3].map((salt) => hash32(source, salt)).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-4${hex.slice(13, 16)}-a${hex.slice(17, 20)}-${hex.slice(20, 32)}`;
}

function ratioBucket(seed, identity, count) {
  return Number.parseInt(hash32(`${seed}|${identity}`, 0x736), 16) % count;
}

function requireBucket(bucket) {
  if (!Number.isInteger(bucket) || bucket < 0 || bucket >= 100) {
    throw new TypeError("fixture bucket must be an integer from 0 through 99");
  }
}

export function gpuCountForBucket(bucket) {
  requireBucket(bucket);
  if (bucket < 80) return 1;
  if (bucket < 95) return 2;
  return 4;
}

export function durationForBucket(bucket) {
  requireBucket(bucket);
  if (bucket < 50) return 2;
  if (bucket < 80) return 5;
  return 10;
}

export function fixtureGpuCountForOrdinal(ordinal) {
  if (!Number.isInteger(ordinal) || ordinal < 0) throw new TypeError("fixture ordinal must be a non-negative integer");
  return gpuCountForBucket(ratioBucket(PROFILE.seed, `gpu|${ordinal}`, 100));
}

export function fixtureDurationForOrdinal(ordinal) {
  if (!Number.isInteger(ordinal) || ordinal < 0) throw new TypeError("fixture ordinal must be a non-negative integer");
  return durationForBucket(ratioBucket(PROFILE.seed, `duration|${ordinal}`, 100));
}

export function buildFixturePlan(dataset, { sourceRevision, fixtureEpochUtc }) {
  const counts = PROFILE.datasets[dataset];
  if (!counts) throw new TypeError("dataset must be SCA-1X or SCA-5X");
  if (!/^[0-9a-f]{40}$/.test(sourceRevision || "")) throw new TypeError("source revision must be a full SHA");
  if (!Number.isFinite(Date.parse(fixtureEpochUtc || "")) || !fixtureEpochUtc.endsWith("Z")) {
    throw new TypeError("fixture epoch must be an explicit UTC timestamp");
  }

  const clientIds = Array.from({ length: 552 }, (_, i) => fixtureId("client", i));
  const clientAccounts = clientIds.map((id, index) => ({
    user_id: id,
    login_name: `perf736-client-${String(index + 1).padStart(4, "0")}`,
    role: "CLIENT",
  }));
  const workerIds = Array.from({ length: counts.workers }, (_, i) => fixtureId("worker", i));
  const activeWorkerIds = workerIds.slice(0, 147);
  const adminAccounts = Array.from({ length: 37 }, (_, i) => ({
    user_id: fixtureId("admin", i),
    login_name: `perf736-admin-${String(i + 1).padStart(3, "0")}`,
    role: "ADMIN",
  }));
  const listings = Array.from({ length: counts.listings }, (_, i) => ({
    id: fixtureId("listing", i),
    worker_id: workerIds[Math.floor(i / 3)],
    status: Math.floor(i / 3) < 147 ? "ACTIVE" : "PAUSED",
    total_gpu_count: 4,
    allocated_gpu_count: 0,
    mock_price_per_hour: "12.50",
    reserved_for_worker_price_edit: i % 3 === 2 && Math.floor(i / 3) < 147,
    worker_price_edit_value: i % 3 === 2 && Math.floor(i / 3) < 147 ? "13.50" : null,
  }));
  const terminalJobs = Array.from({ length: counts.terminalJobs }, (_, i) => ({
    id: fixtureId("terminal-job", i),
    client_id: clientAccounts[i % clientAccounts.length].user_id,
    worker_id: activeWorkerIds[i % activeWorkerIds.length],
    listing_id: listings[(i % activeWorkerIds.length) * 3].id,
    lifecycle: "terminal_with_signed_result",
      gpu_count: fixtureGpuCountForOrdinal(i),
      duration_seconds: fixtureDurationForOrdinal(i),
    outcome_bucket: ["SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS", "JOB_FAULT", "WORKER_FAULT"][
      ratioBucket(PROFILE.seed, `outcome|${i}`, 10)
    ],
      terminal_age_days: 1 + (ratioBucket(PROFILE.seed, `age|${i}`, 7)),
  }));
  const queuedJobs = Array.from({ length: counts.queuedJobs }, (_, i) => ({
    id: fixtureId("queued-job", i),
    client_id: clientAccounts[i % clientAccounts.length].user_id,
    worker_id: activeWorkerIds[i % activeWorkerIds.length],
    listing_id: listings[(i % activeWorkerIds.length) * 3].id,
    status: "QUEUED",
    gpu_count: fixtureGpuCountForOrdinal(i),
    duration_seconds: fixtureDurationForOrdinal(i),
    allocated_gpu_count: 0,
  }));
  const manifest = {
    schema: "perf736.fixture-plan.v1",
    profile: PROFILE.id,
    seed: PROFILE.seed,
    dataset,
    source_revision: sourceRevision,
    fixture_epoch_utc: new Date(Date.parse(fixtureEpochUtc)).toISOString(),
    counts: {
    clients: clientAccounts.length,
    admins: adminAccounts.length,
      workers: counts.workers,
      active_workers: activeWorkerIds.length,
      listings: listings.length,
      terminal_jobs: terminalJobs.length,
      queued_jobs: queuedJobs.length,
    },
    client_accounts: clientAccounts,
    admin_accounts: adminAccounts,
    workers: workerIds.map((id, index) => ({
      id,
      user_id: fixtureId("worker-user", index),
      login_name: `perf736-worker-${String(index + 1).padStart(4, "0")}`,
      status: index < 147 ? "ACTIVE" : "DISABLED",
      active_test_worker: index < 147,
    })),
    listings,
    terminal_jobs: terminalJobs,
    queued_jobs: queuedJobs,
  };
  const canonical = JSON.stringify(manifest);
  manifest.plan_sha256 = createHash("sha256").update(canonical).digest("hex");
  return manifest;
}

export function compareBaselinePreserved(oneX, fiveX) {
  try {
    validateFixturePlan(oneX);
    validateFixturePlan(fiveX);
  } catch {
    return false;
  }
  if (oneX.dataset !== "SCA-1X" || fiveX.dataset !== "SCA-5X" || oneX.source_revision !== fiveX.source_revision) return false;
  for (const field of ["client_accounts", "admin_accounts", "workers", "listings", "terminal_jobs", "queued_jobs"]) {
    const left = oneX[field];
    const right = fiveX[field];
    if (!Array.isArray(left) || !Array.isArray(right) || right.length < left.length) return false;
    for (let i = 0; i < left.length; i += 1) {
      if (JSON.stringify(left[i]) !== JSON.stringify(right[i])) return false;
    }
  }
  return oneX.seed === fiveX.seed && oneX.fixture_epoch_utc === fiveX.fixture_epoch_utc;
}

export function validateFixturePlan(plan) {
  if (!plan || typeof plan !== "object") throw new TypeError("fixture plan is required");
  let expected;
  try {
    expected = buildFixturePlan(plan.dataset, { sourceRevision: plan.source_revision, fixtureEpochUtc: plan.fixture_epoch_utc });
  } catch {
    throw new TypeError("fixture plan metadata is invalid");
  }
  if (JSON.stringify(plan) !== JSON.stringify(expected)) throw new TypeError("fixture plan differs from deterministic approved graph");
  return plan;
}
