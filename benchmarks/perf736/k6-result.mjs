export const K6_THRESHOLD_FAILURE_EXIT_CODE = 99;

export function classifyK6Result(exitCode) {
  if (!Number.isInteger(exitCode) || exitCode < 0) {
    return Object.freeze({ execution_status: "FAILED", runner_exit_code: 1, thresholds_passed: false });
  }
  if (exitCode === 0) {
    return Object.freeze({ execution_status: "COMPLETED", runner_exit_code: 0, thresholds_passed: true });
  }
  if (exitCode === K6_THRESHOLD_FAILURE_EXIT_CODE) {
    return Object.freeze({ execution_status: "COMPLETED", runner_exit_code: exitCode, thresholds_passed: false });
  }
  return Object.freeze({ execution_status: "FAILED", runner_exit_code: exitCode, thresholds_passed: false });
}
