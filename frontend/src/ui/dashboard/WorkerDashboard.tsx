import { useEffect, useState } from "react";

import { JobsApiError, readActiveJobs } from "../../api/jobs";
import type { JobResponse, JobsApi } from "../../api/jobs";
import { ListingsApiError } from "../../api/listings";
import type { Listing, ListingsApi } from "../../api/listings";
import { EmptyState, Notice, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import { formatCount, formatDateTime, formatSuccessRate } from "../design-system/format";
import { Icon } from "../design-system/icons";
import { JobStatusBadge, safeJobErrorMessage } from "../jobs/JobsPage";
import { MY_LISTINGS_HREF } from "../shell/routes";
import { getJobDisplayTitle } from "../jobs/localJobLabels";
import "./dashboard.css";

type Loaded<T> = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; items: T[] };

/** One page of a role-scoped collection; the caller mounts a new instance for each user. */
function useLoaded<T>(read: (signal: AbortSignal) => Promise<{ items: T[] }>, message: (error: unknown) => string, revision: number): Loaded<T> {
  const [state, setState] = useState<Loaded<T>>({ status: "loading" });
  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    read(controller.signal)
      .then((page) => { if (!controller.signal.aborted) setState({ status: "ready", items: page.items }); })
      .catch((error: unknown) => { if (!controller.signal.aborted) setState({ status: "error", message: message(error) }); });
    return () => controller.abort();
    // `read` and `message` are rebuilt on every render; the APIs behind them live as long as this mount.
  }, [revision]);
  return state;
}

export function WorkerDashboard({ jobsApi, listingsApi, activeJobsOnly = false }: { jobsApi: JobsApi; listingsApi: ListingsApi; activeJobsOnly?: boolean }) {
  const [revision, setRevision] = useState(0);
  const listings = useLoaded<Listing>(
    (signal) => listingsApi.list({ scope: "mine", limit: 20 }, signal),
    (error) => error instanceof ListingsApiError ? error.message : "Không tải được Listing.",
    revision,
  );
  const jobs = useLoaded<JobResponse>(
    (signal) => activeJobsOnly ? readActiveJobs(jobsApi, "assigned", signal) : jobsApi.listJobs({ scope: "assigned", limit: 20 }, signal),
    (error) => error instanceof JobsApiError ? safeJobErrorMessage(error) : "Không tải được Job được giao.",
    revision,
  );
  const mine = listings.status === "ready" ? listings.items : null;
  const refresh = () => setRevision((value) => value + 1);

  return (
    <div className="fx-dashboard">
      <PageIntro
        crumbs={["Worker", "Tổng quan"]}
        title="Tổng quan"
        description="Theo dõi GPU, Listing và Job được giao cho bạn."
        actions={<>
          <button type="button" className="fx-button" disabled={listings.status === "loading" || jobs.status === "loading"} onClick={refresh}><Icon name="refresh" />Làm mới</button>
          <a className="fx-action-link fx-action-link--primary" href={MY_LISTINGS_HREF}>Quản lý Listing<Icon name="arrow" /></a>
        </>}
      />
      <div className="fx-stats" role="group" aria-label="Số liệu Worker đã tải">
        <StatCard icon="layers" label="Listing đang hoạt động" value={mine ? formatCount(mine.filter((item) => item.status === "ACTIVE").length) : "--"} />
        <StatCard icon="chip" label="Tổng GPU" value={mine ? formatCount(mine.reduce((total, item) => total + item.total_gpu_count, 0)) : "--"} />
        <StatCard icon="briefcase" label={activeJobsOnly ? "Job đang hoạt động" : "Job được giao"} value={jobs.status === "ready" ? formatCount(jobs.items.length) : "--"} />
        <StatCard icon="shield" label="Uy tín (tỷ lệ thành công)" value={mine?.[0] ? formatSuccessRate(mine[0].worker.reputation.success_rate) : "--"} />
      </div>
      <p className="fx-hint">{activeJobsOnly ? "Số liệu dựa trên các Listing và Job đang hoạt động đã tải." : "Số liệu chỉ tính trên trang dữ liệu đầu tiên (tối đa 20 Listing và 20 Job), không phải tổng của tài khoản."}</p>
      <div className="fx-dashboard-grid">
        <div>
          <Surface>
            <SectionHeading icon="server" title="Listing đã đăng">
              <a className="fx-text-link" href={MY_LISTINGS_HREF}>Xem tất cả<Icon name="arrow" /></a>
            </SectionHeading>
            {listings.status === "loading" && <p role="status">Đang tải Listing…</p>}
            {listings.status === "error" && <p className="fx-alert" role="alert">{listings.message}</p>}
            {mine?.length === 0 && <EmptyState icon="server" title="Chưa có Listing nào"><p>Hãy tạo Listing để bắt đầu cung cấp GPU cho mô phỏng.</p></EmptyState>}
            {mine !== null && mine.length > 0 && (
              <ul className="fx-rows fx-listing-rows" aria-label="Listing đã đăng">
                {mine.slice(0, 5).map((item) => (
                  <li key={item.id}>
                    <span><strong>{item.gpu_model}</strong><small>{item.vram_gb} GB VRAM</small></span>
                    <span>{item.total_gpu_count} GPU</span>
                    <StatusPill tone={item.status === "ACTIVE" ? "success" : "pending"} dot>{item.status === "ACTIVE" ? "Đang hoạt động" : "Đang tạm dừng"}</StatusPill>
                    <time dateTime={item.created_at}>{formatDateTime(item.created_at)}</time>
                  </li>
                ))}
              </ul>
            )}
          </Surface>
          <Surface>
            <SectionHeading icon="briefcase" title={activeJobsOnly ? "Công việc của bạn" : "Job gần đây"}>
              {!activeJobsOnly && <a className="fx-text-link" href="#/jobs">Xem Job<Icon name="arrow" /></a>}
            </SectionHeading>
            {jobs.status === "loading" && <p role="status">Đang tải Job được giao…</p>}
            {jobs.status === "error" && <p className="fx-alert" role="alert">{jobs.message}</p>}
            {jobs.status === "ready" && jobs.items.length === 0 && <EmptyState title={activeJobsOnly ? "Bạn chưa có Job đang hoạt động" : "Chưa có Job được giao"}><p>Job sẽ xuất hiện sau khi hệ thống xác nhận phân bổ.</p></EmptyState>}
            {activeJobsOnly ? (
              <div className="fx-worker-job-links">
                <a className="fx-text-link" href="#/jobs">Xem Job đang hoạt động<Icon name="arrow" /></a>
                <a className="fx-text-link" href="#/history">Xem lịch sử Job<Icon name="arrow" /></a>
              </div>
            ) : jobs.status === "ready" && jobs.items.length > 0 && (
              <ul className="fx-rows fx-job-rows" aria-label="Job được giao gần đây">
                {jobs.items.slice(0, 5).map((job) => {
                  const title = getJobDisplayTitle(job);
                  return (
                    <li key={job.id}>
                      <span>
                        <a className={title ? "fx-job-title" : "fx-id"} href={`#/jobs/${job.id}`} aria-label={title ? `Xem chi tiết: ${title}` : `Xem chi tiết Job ${job.id}`}>{title ?? job.id}</a>
                        <small>{job.duration_seconds} giây</small>
                      </span>
                      <JobStatusBadge status={job.status} />
                      <time dateTime={job.submitted_at}>{formatDateTime(job.submitted_at)}</time>
                      <small>{job.gpu_count} GPU</small>
                    </li>
                  );
                })}
              </ul>
            )}
          </Surface>
        </div>
        <div>
          <Notice tone="brand" title="Trạng thái sẵn sàng chưa được xác nhận">Giá thanh toán đã lưu không có nghĩa nhà cung cấp đã sẵn sàng nhận Job có thanh toán.</Notice>
          <Surface>
            <SectionHeading icon="wallet" title="Ví và quyết toán"><StatusPill tone="pending">Chờ backend</StatusPill></SectionHeading>
            <p className="fx-hint">Chức năng ví, đối soát và quyết toán hiện chưa khả dụng.</p>
          </Surface>
        </div>
      </div>
    </div>
  );
}
