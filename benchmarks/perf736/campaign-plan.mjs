import { PROFILE } from "./profile.mjs";

export const K6_VERSION = "2.4.0";
export const K6_IMAGE = "ghcr.io/grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276";

export function buildCampaignPlan({ sourceRevision, fixtureEpochUtc, runtimeManifestRevision }) {
  if (!/^[0-9a-f]{40}$/.test(sourceRevision || "")) throw new TypeError("campaign must pin a full source revision");
  if (runtimeManifestRevision !== sourceRevision) throw new TypeError("BENCHMARK_CANDIDATE manifest revision must match source");
  if (!Number.isFinite(Date.parse(fixtureEpochUtc || "")) || !fixtureEpochUtc.endsWith("Z")) throw new TypeError("campaign needs a fixed UTC fixture epoch");
  return Object.freeze({
    schema: "perf736.campaign-plan.v1",
    profile: PROFILE.id,
    seed: PROFILE.seed,
    source_revision: sourceRevision,
    fixture_epoch_utc: new Date(Date.parse(fixtureEpochUtc)).toISOString(),
    tool: { name: "k6", version: K6_VERSION, image: K6_IMAGE },
    runs: Object.freeze(["SCA-1X", "SCA-5X"].flatMap((dataset) =>
      Array.from({ length: PROFILE.repetitions }, (_, index) => Object.freeze({ dataset, repetition: index + 1 })))),
  });
}

export function validateCandidateManifest(manifest, sourceRevision) {
  if (!manifest || manifest.profile !== "BENCHMARK_CANDIDATE" || manifest.source_revision !== sourceRevision) {
    throw new TypeError("runtime values must come from a matching BENCHMARK_CANDIDATE manifest");
  }
  if (!manifest.parameters || Object.keys(manifest.parameters).length === 0) throw new TypeError("candidate manifest has no explicit parameters");
  for (const [id, parameter] of Object.entries(manifest.parameters)) {
    if (!parameter || parameter.status !== "BENCHMARK_CANDIDATE" || !("value" in parameter) || !parameter.unit || !parameter.owner || !parameter.source_ref) {
      throw new TypeError(`candidate parameter lacks Agent A manifest metadata: ${id}`);
    }
  }
  return manifest;
}

export function validateHostManifest(manifest, sourceRevision) {
  const text = (value) => typeof value === "string" && value.trim().length > 0;
  const sha256 = (value) => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const pinnedImage = (value) => typeof value === "string" && /^.+@sha256:[0-9a-f]{64}$/.test(value);
  const positive = (value) => Number.isFinite(value) && value > 0;
  const positiveInteger = (value) => Number.isSafeInteger(value) && value > 0;

  if (manifest?.schema !== "perf736.host-manifest.v1" || manifest.source_revision !== sourceRevision) {
    throw new TypeError("host manifest revision mismatch");
  }
  const { load_host: load, sut_host: sut, runtime, network_time: network, configuration_sha256: digest } = manifest;
  const hostIdentityComplete = (host) =>
    text(host?.identity) && text(host?.machine_id) && text(host?.os_kernel) && text(host?.cpu_model);
  if (!hostIdentityComplete(load) || !hostIdentityComplete(sut) ||
      load.identity.trim() === sut.identity.trim() || load.machine_id.trim() === sut.machine_id.trim() ||
      load.vcpus !== 4 || load.memory_gib !== 8 ||
      sut.vcpus !== 8 || sut.memory_gib !== 16 || sut.ssd !== true ||
      sut.no_competing_workloads !== true) {
    throw new TypeError("load/SUT host identity and fixed ADR-007 resources are incomplete");
  }
  if (runtime?.api?.execution_units !== 2 || !text(runtime.api.version) ||
      !positiveInteger(runtime.api.db_pool_size) || !Number.isSafeInteger(runtime.api.db_max_overflow) ||
      runtime.api.db_max_overflow < 0 ||
      runtime?.manager?.processes !== 1 || runtime.manager.poll_interval_seconds !== 2 ||
      !text(runtime.manager.version) || !positiveInteger(runtime.manager.db_pool_size) ||
      !Number.isSafeInteger(runtime.manager.db_max_overflow) || runtime.manager.db_max_overflow < 0 ||
      runtime?.simulator?.processes !== 1 || runtime.simulator.max_in_flight_attempts !== 128 ||
      !text(runtime.simulator.version) ||
      runtime?.postgres?.instances !== 1 || !text(runtime.postgres.version) ||
      !sha256(runtime.postgres.settings_sha256) || !positiveInteger(runtime.postgres.max_connections)) {
    throw new TypeError("runtime topology, versions, PostgreSQL settings, or pool limits do not match ADR-007");
  }
  const services = ["api", "manager", "simulator", "postgres"];
  if (!services.every((service) =>
    positive(manifest.container_limits?.[service]?.cpus) &&
    positiveInteger(manifest.container_limits?.[service]?.memory_bytes) &&
    pinnedImage(manifest.container_images?.[service]))) {
    throw new TypeError("each SUT service needs explicit container limits and a digest-pinned image");
  }
  if (!network || network.isolated_lan !== true || !text(network.identity) ||
      !text(network.ntp_source) || !sha256(network.rtt_samples_sha256)) {
    throw new TypeError("stable isolated LAN, NTP source, and RTT evidence are required");
  }
  const { min_ms: minRtt, p50_ms: p50Rtt, p95_ms: p95Rtt, max_ms: maxRtt } = network.rtt_ms || {};
  if (![minRtt, p50Rtt, p95Rtt, maxRtt].every((value) => Number.isFinite(value) && value >= 0) ||
      minRtt > p50Rtt || p50Rtt > p95Rtt || p95Rtt > maxRtt) {
    throw new TypeError("network RTT distribution is missing or unordered");
  }
  if (!sha256(digest) || manifest.container_images?.k6 !== K6_IMAGE) {
    throw new TypeError("host configuration hash or pinned k6 image is invalid");
  }
}

export function requireCleanSource(porcelain) {
  if (typeof porcelain !== "string" || porcelain.length !== 0) {
    throw new TypeError("benchmark source worktree must be clean");
  }
}
