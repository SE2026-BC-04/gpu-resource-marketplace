import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { spawnSync } from "node:child_process";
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

export function processStartIdentity(pid) {
  if (!Number.isSafeInteger(pid) || pid < 1) return null;
  if (process.platform === "linux") {
    try {
      const stat = readFileSync("/proc/" + pid + "/stat", "ascii");
      const close = stat.lastIndexOf(")");
      if (close < 0) return null;
      const startTicks = stat.slice(close + 2).trim().split(/\s+/)[19];
      return /^\d+$/.test(startTicks || "") ? "linux:" + startTicks : null;
    } catch {
      return null;
    }
  }
  if (process.platform === "win32") {
    const script = "[Console]::Out.Write((Get-Process -Id " + pid + " -ErrorAction Stop).StartTime.ToFileTimeUtc())";
    const result = spawnSync("powershell.exe", [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script,
    ], { encoding: "utf8", windowsHide: true, timeout: 5000 });
    const filetime = result.stdout?.trim();
    return !result.error && result.status === 0 && /^\d+$/.test(filetime || "")
      ? "windows:" + filetime
      : null;
  }
  return null;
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
  if (!attestation || attestation.schema !== "perf736.disposable-api-attestation.v2" || attestation.state !== "CLEAN") {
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
    typeof replica.base_url !== "string" ||
    typeof replica.process_start_identity !== "string" ||
    !/^(?:linux|windows):\d+$/.test(replica.process_start_identity)
  )) throw new TypeError("fixture API replica set is incomplete or mixed");
  if (requireLiveReplicas && attestation.replicas.some((replica) => {
    try {
      process.kill(replica.pid, 0);
    } catch (error) {
      if (error?.code !== "EPERM") return true;
    }
    return processStartIdentity(replica.pid) !== replica.process_start_identity;
  })) throw new TypeError("a fixture API replica no longer matches the verified process generation");
  if (dirtyMarkerExists) throw new TypeError("fixture has a mutation-attempt marker; restore it before campaign admission");
  return attestation;
}
