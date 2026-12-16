import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { existsSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

const SHA256 = /^[0-9a-f]{64}$/;
const DB_NAME = /^gpu_marketplace_perf736_test_[a-z0-9]{1,16}$/;

export function fixtureDirtyMarkerPath(databaseLineageSha256) {
  if (!SHA256.test(databaseLineageSha256 || "")) throw new TypeError("fixture database lineage digest is invalid");
  const stateRoot = process.platform === "win32"
    ? (process.env.LOCALAPPDATA || join(homedir(), "AppData", "Local"))
    : (process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"));
  const stateDirectory = process.platform === "win32"
    ? join(stateRoot, "SE2026-BC-04", "gpu-resource-marketplace", "perf736", "dirty")
    : join(stateRoot, "gpu-resource-marketplace", "perf736", "dirty");
  const canonicalDirectory = existsSync(stateDirectory) ? realpathSync(stateDirectory) : resolve(stateDirectory);
  return resolve(canonicalDirectory, `perf736-fixture-${databaseLineageSha256}.dirty`);
}

export function sha256Text(value) {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

export function validateFixtureAttestation(attestation, {
  planSha256,
  fixtureSha256,
  attestationSha256,
  dirtyMarkerExists,
  replicaUrls,
  requireLiveReplicas = true,
} = {}) {
  if (!attestation || attestation.schema !== "perf736.disposable-api-attestation.v1" || attestation.state !== "CLEAN") {
    throw new TypeError("fixture API attestation is missing or dirty");
  }
  if (attestation.fixture_plan_sha256 !== planSha256 || attestation.fixture_snapshot_sha256 !== fixtureSha256) {
    throw new TypeError("fixture plan and snapshot do not match the API launch attestation");
  }
  if (!SHA256.test(attestationSha256 || "") || !SHA256.test(fixtureSha256 || "")) {
    throw new TypeError("fixture provenance digest is invalid");
  }
  const database = attestation.database_identity;
  const dirtyMarker = attestation.dirty_marker;
  if (
    !database || !DB_NAME.test(database.database_name || "") ||
    !SHA256.test(database.server_instance_sha256 || "") || !SHA256.test(database.database_lineage_sha256 || "")
  ) {
    throw new TypeError("fixture API attestation has no verified disposable database identity");
  }
  if (typeof dirtyMarker !== "string" || !(/^(?:\/|[A-Za-z]:[\\/])/.test(dirtyMarker))) {
    throw new TypeError("fixture API attestation has no absolute dirty-guard path");
  }
  if (resolve(dirtyMarker) !== fixtureDirtyMarkerPath(database.database_lineage_sha256)) {
    throw new TypeError("fixture API attestation dirty guard does not match the verified database lineage");
  }
  if (!Array.isArray(attestation.replicas) || attestation.replicas.length < 1) {
    throw new TypeError("fixture API attestation has no replica set");
  }
  if (replicaUrls && (replicaUrls.length !== attestation.replicas.length || replicaUrls.some((url, index) => url !== attestation.replicas[index]?.base_url))) {
    throw new TypeError("fixture API replica targets do not match the inventory");
  }
  if (attestation.replicas.some((replica) =>
    !Number.isSafeInteger(replica?.pid) || replica.pid < 1 ||
    replica.database_instance_sha256 !== database.server_instance_sha256 ||
    typeof replica.base_url !== "string"
  )) throw new TypeError("fixture API replica set is incomplete or mixed");
  if (requireLiveReplicas && attestation.replicas.some((replica) => {
    try {
      process.kill(replica.pid, 0);
      return false;
    } catch (error) {
      return error?.code !== "EPERM";
    }
  })) throw new TypeError("a fixture API replica from the verified launch is no longer active");
  if (dirtyMarkerExists) throw new TypeError("fixture has a mutation-attempt marker; restore it before campaign admission");
  return attestation;
}
