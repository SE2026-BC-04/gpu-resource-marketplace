export const REQUIRED_CHECKS = Object.freeze([
  "capacity_consistent",
  "allocation_unique",
  "release_counter_consistent",
  "settlement_unique_and_aggregate_consistent",
  "terminal_graph_consistent",
]);

export function evaluateOracleReport(report) {
  if (!report || report.schema !== "perf736.oracle.v1") throw new TypeError("unsupported correctness oracle report");
  if (report.evidence_source !== "native_postgres_read_only_snapshot") {
    throw new TypeError("acceptance oracle requires a native PostgreSQL read-only snapshot");
  }
  if (!/^[0-9a-f]{40}$/.test(report.source_revision || "")) throw new TypeError("oracle source revision is missing");
  if (!/^[0-9a-f]{64}$/.test(report.fixture_sha256 || "")) throw new TypeError("oracle fixture hash is missing");
  if (!report.expected_alembic_revision || report.observed_alembic_revision !== report.expected_alembic_revision) {
    throw new TypeError("oracle database revision does not match the explicit expected revision");
  }
  const checks = report.checks;
  const absent = REQUIRED_CHECKS.filter((key) => !Number.isInteger(checks?.[key]));
  if (absent.length) throw new TypeError(`oracle evidence is incomplete: ${absent.join(",")}`);
  const violations = Object.fromEntries(REQUIRED_CHECKS.map((key) => [key, checks[key]]));
  return Object.freeze({
    verdict: Object.values(violations).every((count) => count === 0) ? "PASS" : "FAIL",
    violations: Object.freeze(violations),
  });
}

export function compareSnapshotCounts(before, after) {
  if (!before || !after || !before.fixture_sha256 || before.fixture_sha256 !== after.fixture_sha256) {
    throw new TypeError("before/after snapshots must use the same fixture hash");
  }
  const allowed = ["accepted_submissions", "allocation_rows", "released_allocation_rows", "settlement_rows"];
  for (const name of allowed) {
    if (!Number.isInteger(before[name]) || !Number.isInteger(after[name])) throw new TypeError(`snapshot missing ${name}`);
  }
  return Object.freeze(Object.fromEntries(allowed.map((name) => [name, after[name] - before[name]])));
}
