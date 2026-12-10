export const ACCEPTANCE_SUITES = Object.freeze({
  "TV1-T01": ["backend/tests/test_manager_config.py", "backend/tests/test_manager_revision_read_postgres.py", "backend/tests/test_phase2d_acceptance_support.py"],
  "TV1-T02": ["backend/tests/test_manager_supervisor.py", "backend/tests/test_manager_lifecycle.py"],
  "TV1-T03": ["backend/tests/test_manager_bounded_executor.py", "backend/tests/test_manager_executor_lifecycle.py", "backend/tests/test_manager_scheduler_runtime.py", "backend/tests/test_manager_outbox_runtime.py"],
  "TV1-T04": ["backend/tests/test_manager_fifo_policy.py", "backend/tests/test_phase2d_fifo_properties.py", "backend/tests/test_allocation_reconciliation_postgres.py", "backend/tests/test_job_allocation_races_postgres.py"],
  "TV1-T05": ["backend/tests/test_listing_allocation_races_postgres.py", "backend/tests/test_job_allocation_races_postgres.py"],
  "TV1-T06": ["backend/tests/test_allocation_transaction_outcomes.py", "backend/tests/test_allocation_transaction_postgres.py", "backend/tests/test_allocation_reconciliation_postgres.py"],
  "TV1-T07": ["backend/tests/test_manager_outbox.py", "backend/tests/test_manager_outbox_executor.py", "backend/tests/test_outbox_delivery_postgres.py", "backend/tests/test_phase2d_outbox_retry_support.py"],
  "TV1-T08": ["backend/tests/test_manager_outbox.py", "backend/tests/test_manager_outbox_executor.py", "backend/tests/test_outbox_delivery_report_postgres.py"],
  "TV1-T09": ["backend/tests/test_result_ingress_provider.py", "backend/tests/test_result_ingress_provider_postgres.py", "backend/tests/test_api_auth_mount.py"],
  "TV1-T10": ["simulator/tests/test_dispatch_cache_integration.py", "simulator/tests/test_attempt_cache.py", "simulator/tests/test_signed_result_v1.py", "backend/tests/test_manager_finalization.py"],
  "TV1-T11": ["backend/tests/test_manager_finalization.py", "backend/tests/test_finalization_repository_terminal_postgres.py"],
  "TV1-T12": ["backend/tests/test_manager_finalization.py", "backend/tests/test_result_ingress_provider_postgres.py"],
  "TV1-T13": ["backend/tests/test_trusted_verification_read_postgres.py", "backend/tests/test_trusted_verification_read.py", "simulator/tests/test_signed_v1.py"],
  "TV1-T14": ["backend/tests/test_api_auth_mount.py", "backend/tests/test_api_jobs_mount.py", "backend/tests/test_api_listings_mount.py", "backend/tests/test_grants.py"],
  "TV1-T15": ["backend/tests/test_manager_lifecycle.py", "backend/tests/test_manager_executor_lifecycle.py", "backend/tests/test_phase1_runtime_http_postgres_e2e.py", "backend/tests/test_unit_of_work_report_postgres.py", "backend/tests/test_unit_of_work_report_admission_postgres.py"],
  "TV1-T16": ["backend/tests/test_phase1_runtime_http_postgres_e2e.py"],
  "GATE-A": ["backend/tests/test_trusted_verification_read_postgres.py", "backend/tests/test_finalization_repository_terminal_postgres.py", "backend/tests/test_phase2_role_grants_postgres.py"],
  "GATE-B": ["backend/tests/test_phase2_role_grants_postgres.py", "backend/tests/test_manager_revision_read_postgres.py"],
  "D-19": ["backend/tests/test_outbox_delivery_report_postgres.py"],
  "RETENTION-PURGE": ["backend/tests/test_job_purge_migration_postgres.py", "backend/tests/test_job_purge_postgres.py", "backend/tests/test_purge_hold_order_postgres.py"],
  "NATIVE-POSTGRES": ["backend/tests/test_phase2_role_grants_postgres.py", "backend/tests/test_unit_of_work_postgres.py", "backend/tests/test_phase2d_acceptance_support.py"],
  "FAULT-SHUTDOWN-RECOVERY": ["backend/tests/test_manager_executor_lifecycle.py", "backend/tests/test_manager_supervisor.py", "backend/tests/test_unit_of_work_report_postgres.py"],
});

export function planAcceptance(ids, exists, env = {}) {
  const planned = [];
  for (const id of ids) {
    const paths = ACCEPTANCE_SUITES[id];
    if (!paths) throw new TypeError(`unknown acceptance suite: ${id}`);
    const absent = paths.filter((path) => !exists(path));
    if (absent.length) {
      planned.push({ id, status: "BLOCKED", phase2_acceptance: "BLOCKED", phase2_reason: "component evidence only; integrated Phase 2 runtime scenarios are not present", reason: "mapped existing suite path is absent", paths: absent });
    } else if (id === "TV1-T16" && env.PHASE2_INTEGRATED_CANDIDATE !== "1") {
      planned.push({ id, status: "BLOCKED", phase2_acceptance: "BLOCKED", phase2_reason: "component evidence only; integrated Phase 2 runtime scenarios are not present", reason: "exact integrated candidate is not explicitly enabled", paths });
    } else if ((id === "GATE-A" || id === "GATE-B") && env.PHASE2_GATE_ACCEPTANCE !== "1") {
      planned.push({ id, status: "BLOCKED", phase2_acceptance: "BLOCKED", phase2_reason: "component evidence only; integrated Phase 2 runtime scenarios are not present", reason: "Gate A/B execution is not enabled by this runner", paths });
    } else {
      planned.push({ id, status: "READY_COMPONENT", phase2_acceptance: "BLOCKED", phase2_reason: "component evidence only; integrated Phase 2 runtime scenarios are not present", reason: "reuses existing tests; integrated acceptance still needs owner evidence", paths });
    }
  }
  return planned;
}

export function summarizeJUnitXml(xml) {
  if (typeof xml !== "string" || !xml.trim()) throw new TypeError("JUnit XML report is required");
  const suites = [...xml.matchAll(/<testsuite\b([^>]*)>/g)].map((match) => match[1]);
  if (!suites.length) throw new TypeError("JUnit XML contains no testsuite records");
  const attribute = (attrs, name) => {
    const match = attrs.match(new RegExp(`\\b${name}="(\\d+)"`));
    return match ? Number(match[1]) : null;
  };
  const sum = (name) => suites.reduce((total, attrs) => total + (attribute(attrs, name) ?? 0), 0);
  const tests = sum("tests");
  const failures = sum("failures");
  const errors = sum("errors");
  const suiteSkipped = suites.reduce((total, attrs) => total + (attribute(attrs, "skipped") ?? 0), 0);
  const testcaseSkipped = [...xml.matchAll(/<testcase\b[^>]*>[\s\S]*?<skipped\b/g)].length;
  const skipped = suiteSkipped || testcaseSkipped;
  const component_status = failures || errors ? "FAIL" : tests > 0 && skipped === 0 ? "PASS" : "BLOCKED";
  return Object.freeze({ tests, failures, errors, skipped, component_status, phase2_acceptance: "BLOCKED" });
}
