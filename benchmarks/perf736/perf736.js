import http from "k6/http";
import exec from "k6/execution";
import { check, fail, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";
import { ACTIONS, PROFILE, cohortIdentity, correlationId, scenarioOptions, selectAction, selectFixtureItem, validateAccountsManifest, weightedChoice } from "./profile.mjs";

const plateauReadMs = new Trend("perf736_read_latency_ms", true);
const plateauSubmitMs = new Trend("perf736_submit_latency_ms", true);
const acceptedReads = new Counter("perf736_successful_reads");
const acceptedSubmits = new Counter("perf736_accepted_submits");
const unexpected5xx = new Rate("perf736_unexpected_5xx");
const unexpected4xx = new Counter("perf736_unexpected_4xx");
const transportFailures = new Counter("perf736_transport_failures");
const failedChecks = new Counter("perf736_failed_checks");
const allResponses = new Counter("perf736_all_responses");
const selectedActions = new Counter("perf736_selected_actions");
const completedActions = new Counter("perf736_completed_actions");

export const options = {
  scenarios: scenarioOptions(),
  thresholds: {
    perf736_read_latency_ms: [`p(95)<=${PROFILE.targets.readP95Ms}`],
    perf736_submit_latency_ms: [`p(95)<=${PROFILE.targets.submitP95Ms}`],
    perf736_successful_reads: ["count>=1000"],
    perf736_accepted_submits: ["count>=500"],
    perf736_unexpected_5xx: [`rate<${PROFILE.targets.unexpected5xxRate}`],
  },
  summaryTrendStats: ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
};

const dataset = __ENV.PERF736_DATASET;
const repetition = Number.parseInt(__ENV.PERF736_REPETITION || "", 10);
const sourceRevision = __ENV.PERF736_SOURCE_REVISION;
const fixtureHash = __ENV.PERF736_FIXTURE_SHA256;
const fixtureEpoch = __ENV.PERF736_FIXTURE_EPOCH_UTC;
const manifest = JSON.parse(open(__ENV.PERF736_ACCOUNTS_JSON));
const accounts = validateAccountsManifest(manifest, dataset).accounts;
const baseUrl = (__ENV.PERF736_BASE_URL || "").replace(/\/$/, "");

if (!/^https?:\/\//.test(baseUrl)) fail("PERF736_BASE_URL must be an explicit HTTP(S) SUT URL");
if (!/^[0-9a-f]{40}$/.test(sourceRevision || "") || sourceRevision !== manifest.source_revision) {
  fail("PERF736_SOURCE_REVISION must match the account manifest");
}
if (!/^[0-9a-f]{64}$/.test(fixtureHash || "") || fixtureHash !== manifest.fixture_sha256) {
  fail("PERF736_FIXTURE_SHA256 must match the account manifest");
}
if (!fixtureEpoch || fixtureEpoch !== manifest.fixture_epoch_utc) fail("fixture epoch mismatch");
if (!Number.isInteger(repetition) || repetition < 1 || repetition > PROFILE.repetitions) fail("repetition must be 1..3");

const runTag = { dataset, repetition: String(repetition), profile: PROFILE.id };
const sleepSeconds = PROFILE.thinkSeconds;

function currentAccount(role) {
  const list = accounts[role];
  const identity = cohortIdentity(exec.vu.idInTest);
  if (identity.role !== role) fail("VU role does not match its assigned cohort");
  const index = identity.index;
  const account = list[index];
  if (!account || !account.access_token) fail("missing per-user authenticated account");
  return { ...account, role, index };
}

function jsonHeaders(account, operation) {
  return {
    Authorization: `Bearer ${account.access_token}`,
    Accept: "application/json",
    "Content-Type": "application/json",
    ...(operation === "submit_job" ? {
      "Idempotency-Key": `perf736-${dataset}-${repetition}-${account.profile_id}-${exec.vu.idInTest}-${exec.vu.iterationInScenario}`,
    } : {}),
  };
}

function request(account, action, method, path, body = undefined, expected = (status) => status >= 200 && status < 300) {
  const plateau = Date.now() - exec.scenario.startTime >= PROFILE.rampSeconds * 1000;
  const requestId = correlationId(dataset, repetition, exec.vu.idInTest, exec.vu.iterationInScenario);
  const tags = { ...runTag, role: account.role, operation: action.id, phase: plateau ? "plateau" : "ramp" };
  const responseTags = { ...tags, request_id: requestId };
  const params = { headers: { ...jsonHeaders(account, action.id), "X-Perf736-Request-Id": requestId, "X-Perf736-Operation": action.kind }, tags };
  const response = http.request(method, `${baseUrl}${path}`, body === undefined ? null : JSON.stringify(body), params);
  completedActions.add(1, tags);
  allResponses.add(1, responseTags);
  unexpected5xx.add(response.status >= 500 && response.status <= 599, tags);
  if (response.status >= 400 && response.status <= 499) unexpected4xx.add(1, tags);
  if (response.status === 0) transportFailures.add(1, tags);
  if (plateau && action.kind === "read" && response.status >= 200 && response.status < 300) {
    plateauReadMs.add(response.timings.duration, tags);
    acceptedReads.add(1, tags);
  }
  if (plateau && action.kind === "submit" && (response.status === 200 || response.status === 201)) {
    plateauSubmitMs.add(response.timings.duration, tags);
    acceptedSubmits.add(1, tags);
  }
  const ok = check(response, { [`${action.id} accepted`]: expected });
  if (!ok) failedChecks.add(1, tags);
  sleep(sleepSeconds);
  return response;
}

function choose(role, account) {
  const action = selectAction(role, PROFILE.seed, account.profile_id, exec.vu.idInTest, exec.vu.iterationInScenario);
  const plateau = Date.now() - exec.scenario.startTime >= PROFILE.rampSeconds * 1000;
  selectedActions.add(1, { ...runTag, role, phase: plateau ? "plateau" : "ramp" });
  return action;
}

function requireItem(items, label) {
  if (!Array.isArray(items) || items.length === 0) fail(`fixture has no ${label}`);
  return selectFixtureItem(items, exec.vu.iterationInScenario);
}

export function runClient() {
  const account = currentAccount("CLIENT");
  const action = choose("CLIENT", account);
  if (action.id === "browse_listings") return request(account, action, "GET", "/api/v1/gpu-listings?scope=marketplace&limit=20");
  if (action.id === "read_job") return request(account, action, "GET", `/api/v1/jobs/${requireItem(account.job_ids, "owned client Job")}`);
  if (action.id === "read_signed_result") return request(account, action, "GET", `/api/v1/jobs/${requireItem(account.signed_result_job_ids, "accepted signed-result Job")}/signed-result`);
  if (action.id === "submit_job") {
    const fixture = requireItem(account.submit_listings, "submission Listing");
    return request(account, action, "POST", "/api/v1/jobs", {
      listing_id: fixture.listing_id,
      gpu_count: weightedChoice([1, 2, 4], [80, 15, 5], PROFILE.seed, account.profile_id, "CLIENT", exec.vu.idInTest, exec.vu.iterationInScenario, "gpu_count"),
      duration_seconds: weightedChoice([2, 5, 10], [50, 30, 20], PROFILE.seed, account.profile_id, "CLIENT", exec.vu.idInTest, exec.vu.iterationInScenario, "duration_seconds"),
    }, (status) => status === 201 || status === 200);
  }
  fail("unmapped Client action");
}

export function runWorker() {
  const account = currentAccount("WORKER");
  const action = choose("WORKER", account);
  if (action.id === "read_owned_listings") return request(account, action, "GET", "/api/v1/gpu-listings?scope=mine&limit=20");
  if (action.id === "read_assigned_jobs") return request(account, action, "GET", "/api/v1/jobs?scope=assigned&limit=20");
  if (action.id === "read_reputation") return request(account, action, "GET", `/api/v1/workers/${account.worker_id}/reputation`);
  if (action.id === "edit_mock_price") {
    const listing = requireItem(account.reserved_price_listings, "reserved Worker price-edit Listing");
    return request(account, action, "PATCH", `/api/v1/gpu-listings/${listing.listing_id}`, { mock_price_per_hour: listing.next_price });
  }
  fail("unmapped Worker action");
}

export function runAdmin() {
  const account = currentAccount("ADMIN");
  const action = choose("ADMIN", account);
  if (action.id === "read_dashboard") return request(account, action, "GET", "/api/v1/dashboard/admin");
  if (action.id === "read_all_jobs") return request(account, action, "GET", "/api/v1/jobs?scope=all&limit=20");
  if (action.id === "review_dispute_or_reputation") {
    // API-OPEN's approved read surface is per-Job dispute plus Worker reputation; no collection route is invented.
    const item = requireItem(account.review_targets, "Admin dispute/reputation review target");
    if (item.kind === "dispute") return request(account, action, "GET", `/api/v1/jobs/${item.job_id}/dispute`);
    if (item.kind === "reputation") return request(account, action, "GET", `/api/v1/workers/${item.worker_id}/reputation`);
    fail("Admin review target must name a documented dispute or reputation read");
  }
  fail("unmapped Admin action");
}

export function runMixed() {
  const { role } = cohortIdentity(exec.vu.idInTest);
  if (role === "CLIENT") return runClient();
  if (role === "WORKER") return runWorker();
  if (role === "ADMIN") return runAdmin();
  fail("unmapped PERF-736 role");
}
