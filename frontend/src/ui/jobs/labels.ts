import type { JobFailureReason, JobStatus } from "../../api/jobs";

export const jobStatusLabels: Record<JobStatus, string> = {
  QUEUED: "Đang chờ",
  RUNNING: "Đang chạy",
  COMPLETED: "Hoàn thành",
  FAILED: "Thất bại",
  CANCELLED: "Đã hủy",
};

export const failureLabels: Record<JobFailureReason, string> = {
  WORKER_FAULT: "Lỗi Worker",
  JOB_FAULT: "Lỗi Job",
  SYSTEM_FAULT: "Lỗi hệ thống",
};
