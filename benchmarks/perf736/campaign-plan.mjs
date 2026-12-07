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

export function requireCleanSource(porcelain) {
  if (typeof porcelain !== "string" || porcelain.length !== 0) {
    throw new TypeError("benchmark source worktree must be clean");
  }
}
