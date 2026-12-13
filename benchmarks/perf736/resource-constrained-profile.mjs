import { PROFILE } from "./profile.mjs";

export const RESOURCE_CONSTRAINED_PROFILE = "RESOURCE_CONSTRAINED_BENCHMARK";
export const CONTROLLED_STAGE_TARGETS = Object.freeze([50, 100, 200, 400, 736]);

function positiveSeconds(value, label) {
  if (!Number.isSafeInteger(value) || value <= 0) throw new TypeError(`${label} must be an explicit positive integer`);
  return value;
}

function optionalNonNegativeSafeInteger(value) {
  return value === null || (Number.isSafeInteger(value) && value >= 0);
}

function validateHostObservation(hostObservation) {
  if (!hostObservation || hostObservation.profile !== RESOURCE_CONSTRAINED_PROFILE ||
      typeof hostObservation.sut_host_identity !== "string" || !hostObservation.sut_host_identity.trim() ||
      hostObservation.sut_host_identity !== hostObservation.load_host_identity) {
    throw new TypeError("resource-constrained profile must describe the measured shared host");
  }
  const integerFields = [
    "physical_logical_cpu_count", "physical_memory_bytes", "physical_available_memory_bytes",
    "docker_memory_limit_bytes", "container_memory_limit_bytes", "container_memory_current_bytes",
  ];
  if (typeof hostObservation.physical_cpu_model !== "string" || !hostObservation.physical_cpu_model.trim() ||
      typeof hostObservation.docker_version !== "string" || !hostObservation.docker_version.trim() ||
      integerFields.some((field) => !Number.isSafeInteger(hostObservation[field]) || hostObservation[field] < 0) ||
      !optionalNonNegativeSafeInteger(hostObservation.docker_swap_limit_bytes) ||
      !optionalNonNegativeSafeInteger(hostObservation.docker_swap_used_bytes) ||
      hostObservation.physical_logical_cpu_count < 1 || hostObservation.physical_memory_bytes < 1 ||
      hostObservation.docker_memory_limit_bytes < 1 || hostObservation.container_memory_limit_bytes < 1 ||
      hostObservation.physical_available_memory_bytes > hostObservation.physical_memory_bytes ||
      (hostObservation.docker_swap_used_bytes !== null && hostObservation.docker_swap_limit_bytes !== null &&
        hostObservation.docker_swap_used_bytes > hostObservation.docker_swap_limit_bytes) ||
      hostObservation.container_memory_current_bytes > hostObservation.container_memory_limit_bytes ||
      hostObservation.container_memory_limit_bytes > hostObservation.docker_memory_limit_bytes) {
    throw new TypeError("complete measured resource observation is required");
  }
}

export function buildResourceConstrainedProfile({
  sourceRevision,
  sourceTree,
  dataset,
  fixtureSha256,
  fixtureEpochUtc,
  rampSeconds,
  holdSeconds,
  hostObservation,
}) {
  if (![sourceRevision, sourceTree, fixtureSha256, fixtureEpochUtc].every(value => typeof value === "string")) {
    throw new TypeError("source and fixture identifiers must be strings");
  }
  if (!/^[0-9a-f]{40}$/.test(sourceRevision || "") || !/^[0-9a-f]{40}$/.test(sourceTree || "")) {
    throw new TypeError("resource-constrained profile must pin the exact source commit and tree");
  }
  if (!/^[0-9a-f]{64}$/.test(fixtureSha256 || "") || dataset !== "SCA-1X") {
    throw new TypeError("resource-constrained execution requires the exact SCA-1X fixture");
  }
  if (!Number.isFinite(Date.parse(fixtureEpochUtc || "")) || !fixtureEpochUtc.endsWith("Z")) {
    throw new TypeError("fixture epoch must be an explicit UTC timestamp");
  }
  const ramp = positiveSeconds(rampSeconds, "stage ramp duration");
  const hold = positiveSeconds(holdSeconds, "stage hold duration");
  validateHostObservation(hostObservation);
  return Object.freeze({
    schema: "perf736.resource-constrained-execution.v1",
    classification: RESOURCE_CONSTRAINED_PROFILE,
    normative_profile: PROFILE.id,
    normative_acceptance: "NOT_EVALUATED",
    source_revision: sourceRevision,
    source_tree: sourceTree,
    dataset,
    fixture_sha256: fixtureSha256,
    fixture_epoch_utc: new Date(Date.parse(fixtureEpochUtc)).toISOString(),
    host_observation: Object.freeze({ ...hostObservation }),
    stage_policy: Object.freeze({
      ramp_seconds: ramp,
      hold_seconds: hold,
      targets_vus: CONTROLLED_STAGE_TARGETS,
      stop_on_nonzero_exit: true,
    }),
    measured_profile: Object.freeze({
      ramp_seconds: PROFILE.rampSeconds,
      plateau_seconds: PROFILE.plateauSeconds,
      read_p95_ms: PROFILE.targets.readP95Ms,
      submit_p95_ms: PROFILE.targets.submitP95Ms,
      unexpected_5xx_rate: PROFILE.targets.unexpected5xxRate,
    }),
  });
}

export function validateResourceConstrainedProfile(profile) {
  if (!profile || profile.schema !== "perf736.resource-constrained-execution.v1" ||
      profile.classification !== RESOURCE_CONSTRAINED_PROFILE ||
      profile.normative_profile !== PROFILE.id || profile.normative_acceptance !== "NOT_EVALUATED" ||
      profile.dataset !== "SCA-1X" ||
      JSON.stringify(profile.stage_policy?.targets_vus) !== JSON.stringify(CONTROLLED_STAGE_TARGETS) ||
      profile.stage_policy?.stop_on_nonzero_exit !== true) {
    throw new TypeError("resource-constrained profile is incomplete or misclassified");
  }
  const expected = buildResourceConstrainedProfile({
    sourceRevision: profile.source_revision,
    sourceTree: profile.source_tree,
    dataset: profile.dataset,
    fixtureSha256: profile.fixture_sha256,
    fixtureEpochUtc: profile.fixture_epoch_utc,
    rampSeconds: profile.stage_policy.ramp_seconds,
    holdSeconds: profile.stage_policy.hold_seconds,
    hostObservation: profile.host_observation,
  });
  if (profile.fixture_epoch_utc !== expected.fixture_epoch_utc ||
      profile.measured_profile?.ramp_seconds !== PROFILE.rampSeconds ||
      profile.measured_profile?.plateau_seconds !== PROFILE.plateauSeconds) {
    throw new TypeError("invalid fixture epoch or measured timing");
  }
  if (profile.measured_profile?.read_p95_ms !== PROFILE.targets.readP95Ms ||
      profile.measured_profile?.submit_p95_ms !== PROFILE.targets.submitP95Ms ||
      profile.measured_profile?.unexpected_5xx_rate !== PROFILE.targets.unexpected5xxRate) {
    throw new TypeError("resource-constrained profile must retain normative latency and 5xx thresholds");
  }
  return profile;
}

export function stageScenarioOptions(profile, targetVus) {
  validateResourceConstrainedProfile(profile);
  if (!CONTROLLED_STAGE_TARGETS.includes(targetVus)) throw new TypeError("stage target is outside the approved ramp sequence");
  return Object.freeze({
    scenarios: {
      mixed: {
        executor: "ramping-vus",
        startVUs: 0,
        stages: [
          { duration: `${profile.stage_policy.ramp_seconds}s`, target: targetVus },
          { duration: `${profile.stage_policy.hold_seconds}s`, target: targetVus },
        ],
        exec: "runMixed",
      },
    },
    thresholds: {
      perf736_read_latency_ms: [`p(95)<=${PROFILE.targets.readP95Ms}`],
      perf736_submit_latency_ms: [`p(95)<=${PROFILE.targets.submitP95Ms}`],
      perf736_unexpected_5xx: [`rate<${PROFILE.targets.unexpected5xxRate}`],
    },
  });
}
