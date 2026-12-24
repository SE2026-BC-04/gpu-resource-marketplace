export const PROFILE = Object.freeze({
  id: "PERF-736-V1",
  seed: 20261017,
  rampSeconds: 120,
  plateauSeconds: 600,
  thinkSeconds: 5,
  repetitions: 3,
  roles: Object.freeze({ CLIENT: 552, WORKER: 147, ADMIN: 37 }),
  datasets: Object.freeze({
    "SCA-1X": Object.freeze({ workers: 200, listings: 600, terminalJobs: 12000, queuedJobs: 600 }),
    "SCA-5X": Object.freeze({ workers: 1000, listings: 3000, terminalJobs: 60000, queuedJobs: 3000 }),
  }),
  targets: Object.freeze({ readP95Ms: 2000, submitP95Ms: 3000, unexpected5xxRate: 0.01 }),
});

export const ACTIONS = Object.freeze({
  CLIENT: Object.freeze([
    Object.freeze({ id: "browse_listings", weight: 40, kind: "read" }),
    Object.freeze({ id: "read_job", weight: 30, kind: "read" }),
    Object.freeze({ id: "read_signed_result", weight: 15, kind: "read" }),
    Object.freeze({ id: "submit_job", weight: 15, kind: "submit" }),
  ]),
  WORKER: Object.freeze([
    Object.freeze({ id: "read_owned_listings", weight: 40, kind: "read" }),
    Object.freeze({ id: "read_assigned_jobs", weight: 30, kind: "read" }),
    Object.freeze({ id: "read_reputation", weight: 20, kind: "read" }),
    Object.freeze({ id: "edit_mock_price", weight: 10, kind: "write" }),
  ]),
  ADMIN: Object.freeze([
    Object.freeze({ id: "read_dashboard", weight: 50, kind: "read" }),
    Object.freeze({ id: "read_all_jobs", weight: 30, kind: "read" }),
    Object.freeze({ id: "review_dispute_or_reputation", weight: 20, kind: "read" }),
  ]),
});

function fnv1a(text) {
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash >>> 0;
}

export function deterministicUnit(seed, profileId, role, vuIndex, actionIndex) {
  // Independent deterministic stream per PERF-SEED-V1 identity and action ordinal.
  let state = fnv1a(`${seed}|${profileId}|${role}|${vuIndex}|${actionIndex}`) || 0x9e3779b9;
  state ^= state << 13;
  state ^= state >>> 17;
  state ^= state << 5;
  return (state >>> 0) / 0x100000000;
}

export function selectAction(role, seed, profileId, vuIndex, actionIndex) {
  const actions = ACTIONS[role];
  if (!actions) throw new TypeError("unsupported workload role");
  const value = deterministicUnit(seed, profileId, role, vuIndex, actionIndex) * 100;
  let boundary = 0;
  for (const action of actions) {
    boundary += action.weight;
    if (value < boundary) return action;
  }
  throw new Error("workload weights must total 100");
}

export function weightedChoice(values, weights, seed, profileId, role, vuIndex, actionIndex, dimension) {
  if (!Array.isArray(values) || !Array.isArray(weights) || values.length !== weights.length || weights.reduce((a, b) => a + b, 0) !== 100) {
    throw new TypeError("weighted choice requires matching values and weights totaling 100");
  }
  const value = deterministicUnit(seed, `${profileId}|${dimension}`, role, vuIndex, actionIndex) * 100;
  let boundary = 0;
  for (let i = 0; i < weights.length; i += 1) {
    boundary += weights[i];
    if (value < boundary) return values[i];
  }
  throw new Error("weighted choice failed to select a value");
}

export function selectFixtureItem(items, iterationIndex) {
  if (!Array.isArray(items) || items.length === 0) throw new TypeError("fixture item collection must be non-empty");
  if (!Number.isInteger(iterationIndex) || iterationIndex < 0) throw new TypeError("k6 iteration index must be a non-negative integer");
  return items[iterationIndex % items.length];
}

function buildCohortIdentities() {
  const roles = Object.entries(PROFILE.roles);
  const total = roles.reduce((sum, [, count]) => sum + count, 0);
  const scores = roles.map(() => 0);
  const roleIndices = roles.map(() => 0);
  const identities = [];
  for (let slot = 0; slot < total; slot += 1) {
    for (let index = 0; index < roles.length; index += 1) scores[index] += roles[index][1];
    let selected = 0;
    for (let index = 1; index < roles.length; index += 1) {
      if (scores[index] > scores[selected]) selected = index;
    }
    scores[selected] -= total;
    identities.push(Object.freeze({ role: roles[selected][0], index: roleIndices[selected] }));
    roleIndices[selected] += 1;
  }
  return Object.freeze(identities);
}

const COHORT_IDENTITIES = buildCohortIdentities();

/** Map global k6 VU identity to one role-correct account slot without ramp collisions. */
export function cohortIdentity(vuId) {
  if (!Number.isSafeInteger(vuId) || vuId < 1 || vuId > COHORT_IDENTITIES.length) {
    throw new TypeError("VU identity outside approved cohort");
  }
  return COHORT_IDENTITIES[vuId - 1];
}

export function scenarioOptions() {
  return {
    mixed: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: `${PROFILE.rampSeconds}s`, target: COHORT_IDENTITIES.length },
        { duration: `${PROFILE.plateauSeconds}s`, target: COHORT_IDENTITIES.length },
      ],
      exec: "runMixed",
    },
  };
}

export function validateAccountsManifest(value, dataset) {
  if (!value || value.schema !== "perf736.accounts.v1" || value.dataset !== dataset) {
    throw new TypeError("account manifest schema or dataset mismatch");
  }
  if (!/^[0-9a-f]{40}$/.test(value.source_revision || "")) {
    throw new TypeError("account manifest must name a full source revision");
  }
  if (!/^[0-9a-f]{64}$/.test(value.fixture_sha256 || "")) {
    throw new TypeError("account manifest must name the fixture snapshot hash");
  }
  if (!/^[0-9a-f]{64}$/.test(value.fixture_plan_sha256 || "") || !/^[0-9a-f]{64}$/.test(value.fixture_attestation_sha256 || "") || typeof value.fixture_attestation_id !== "string" || !value.fixture_attestation_id) {
    throw new TypeError("account manifest must bind the fixture plan and clean API launch attestation");
  }
  for (const [role, expected] of Object.entries(PROFILE.roles)) {
    const accounts = value.accounts?.[role];
    if (!Array.isArray(accounts) || accounts.length !== expected) {
      throw new TypeError(`account manifest must contain ${expected} ${role} accounts`);
    }
    const identities = new Set();
    for (const account of accounts) {
      if (!account || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(account.profile_id || "") || typeof account.access_token !== "string" || account.access_token.length < 32) {
        throw new TypeError(`invalid or unauthenticated ${role} account entry`);
      }
      if (identities.has(account.profile_id)) throw new TypeError(`duplicate ${role} profile identity`);
      identities.add(account.profile_id);
    }
  }
  return value;
}


/** Stable, non-secret correlation for one exact workload action. */
export function correlationId(dataset, repetition, vuId, iteration) {
  if (!["SCA-1X", "SCA-5X"].includes(dataset) || !Number.isInteger(repetition) || repetition < 1 || repetition > 3 || !Number.isSafeInteger(vuId) || vuId < 1 || !Number.isSafeInteger(iteration) || iteration < 0) throw new TypeError("invalid correlation inputs");
  return `perf736-${dataset}-${repetition}-${vuId}-${iteration}`;
}
