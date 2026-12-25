import { useEffect, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import { jobsScopeForRole, JobsApiError, JOB_STATUSES } from "../../api/jobs";
import type { JobResponse, JobsApi, JobStatus } from "../../api/jobs";
import { JobStatusBadge, safeJobErrorMessage } from "../jobs/JobsPage";
import { jobStatusLabels } from "../jobs/labels";
import { EmptyState, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import { formatDateTime } from "../design-system/format";
import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import "./dashboard.css";

const statusCards: Record<JobStatus, { icon: IconName; tone: "pending" | "info" | "success" | "error" | "neutral" }> = {
  QUEUED: { icon: "clock", tone: "pending" },
  RUNNING: { icon: "play", tone: "info" },
  COMPLETED: { icon: "check", tone: "success" },
  FAILED: { icon: "close", tone: "error" },
  CANCELLED: { icon: "ban", tone: "neutral" },
};

type DashboardResult = {
  requestKey: string;
  jobs: JobResponse[];
  error: unknown | null;
};

function errorMessage(error: unknown): string {
  if (error instanceof JobsApiError) return safeJobErrorMessage(error);
  return "Không tải được Job. Hãy thử lại.";
}

export function ClientDashboard({ api, user }: { api: JobsApi; user: AuthUser }) {
  const [reload, setReload] = useState(0);
  const requestKey = JSON.stringify([user.id, user.role, reload]);
  const requestKeyRef = useRef(requestKey);
  const [result, setResult] = useState<DashboardResult | null>(null);
  requestKeyRef.current = requestKey;
  const currentResult = result?.requestKey === requestKey ? result : null;

  useEffect(() => {
    const controller = new AbortController();
    const expectedKey = requestKey;
    api.listJobs({ scope: jobsScopeForRole(user.role), limit: 20 }, controller.signal)
      .then((collection) => {
        if (!controller.signal.aborted && requestKeyRef.current === expectedKey) {
          setResult({ requestKey: expectedKey, jobs: collection.items, error: null });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && requestKeyRef.current === expectedKey) {
          setResult({ requestKey: expectedKey, jobs: [], error });
        }
      });
    return () => controller.abort();
  }, [api, user.id, user.role, reload]);

  const jobs = currentResult?.jobs ?? [];
  const counts = Object.fromEntries(JOB_STATUSES.map((status) => [
    status,
    jobs.filter((job) => job.status === status).length,
  ])) as Record<JobStatus, number>;

  return (
    <div className="fx-dashboard">
      <PageIntro crumbs={["Client", "Tổng quan"]} title="Tổng quan" />
      <div className="fx-dashboard-grid">
        <div>
          <section className="fx-welcome" aria-labelledby="client-welcome">
            <h2 id="client-welcome">Chào mừng đến với Foxism GPU Marketplace!</h2>
            <p>Tìm, so sánh GPU và gửi các Job mô phỏng của bạn.</p>
            <a className="fx-action-link fx-action-link--primary" href="#/listings">Khám phá Chợ GPU<Icon name="arrow" /></a>
          </section>

          {currentResult && currentResult.error !== null && (
            <div className="fx-alert" role="alert">
              <p>{errorMessage(currentResult.error)}</p>
              <button type="button" className="fx-button" onClick={() => setReload((version) => version + 1)}>Tải lại Job</button>
            </div>
          )}
          {currentResult?.error === null && (
            <>
              <div className="fx-stats" role="group" aria-label="Số Job đã tải theo trạng thái">
                {JOB_STATUSES.map((status) => (
                  <StatCard key={status} {...statusCards[status]} label={jobStatusLabels[status]} value={counts[status]} />
                ))}
              </div>
              <p className="fx-hint">Số liệu chỉ tính trên {jobs.length} Job đã tải trong lần này; có thể còn Job khác.</p>
            </>
          )}

          <Surface>
            <SectionHeading icon="briefcase" title="Job gần đây">
              <button
                type="button"
                className="fx-button"
                disabled={!currentResult || currentResult.error !== null}
                onClick={() => setReload((version) => version + 1)}
              ><Icon name="refresh" />Làm mới Job</button>
            </SectionHeading>
            {!currentResult && <p role="status">Đang tải Job của bạn…</p>}
            {currentResult?.error === null && (jobs.length === 0 ? (
              <EmptyState title="Bạn chưa có Job nào">
                <p>Hãy khám phá Chợ GPU để chọn tài nguyên và tạo Job mô phỏng.</p>
              </EmptyState>
            ) : (
              <ul className="fx-rows fx-job-rows" aria-label="Job gần đây">
                {jobs.slice(0, 5).map((job) => (
                  <li key={job.id}>
                    <span>
                      <a className="fx-id" href={`#/jobs/${job.id}`} aria-label={`Xem chi tiết Job ${job.id}`}>{job.id}</a>
                      <small className="fx-id">Listing {job.listing_id}</small>
                    </span>
                    <JobStatusBadge status={job.status} />
                    <time dateTime={job.submitted_at}>{formatDateTime(job.submitted_at)}</time>
                    <small>{job.gpu_count} GPU</small>
                  </li>
                ))}
              </ul>
            ))}
            <a className="fx-text-link" href="#/jobs">Xem tất cả Job<Icon name="arrow" /></a>
          </Surface>
        </div>
        <div>
          <Surface>
            <SectionHeading icon="wallet" title="Ví và thanh toán"><StatusPill tone="pending">Chờ backend</StatusPill></SectionHeading>
            <p className="fx-hint">Chức năng ví sẽ khả dụng sau khi hệ thống thanh toán được tích hợp.</p>
          </Surface>
          <Surface>
            <SectionHeading icon="history" title="Job đã kết thúc" />
            <p className="fx-hint">Tra cứu, xuất CSV và xem tranh chấp của các Job đã hoàn thành, thất bại hoặc đã hủy.</p>
            <a className="fx-text-link" href="#/history">Xem lịch sử Job<Icon name="arrow" /></a>
          </Surface>
        </div>
      </div>
    </div>
  );
}
