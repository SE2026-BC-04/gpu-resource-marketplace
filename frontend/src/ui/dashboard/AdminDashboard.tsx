import { useEffect, useRef, useState } from "react";

import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
import type { ApiReadiness, ApiReadinessComponent, ApiReadinessState } from "../../api/client";
import type { JobResponse, JobStatus, JobsApi } from "../../api/jobs";
import type { Listing, ListingsApi } from "../../api/listings";
import { Notice, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import type { StatusTone } from "../design-system/components";
import { formatCount } from "../design-system/format";
import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import type { LocalDemoAccountsApi } from "../../api/localDemoAccounts";
import { LocalDemoAccountsPanel } from "./LocalDemoAccountsPanel";
import { getJobDisplayTitle } from "../jobs/localJobLabels";
import "./dashboard.css";

const metrics = [
  ["worker_count", "Worker", "chip"],
  ["listing_count", "Listing", "layers"],
  ["queued_jobs", "Job đang chờ", "clock"],
  ["running_jobs", "Job đang chạy", "play"],
  ["completed_jobs", "Job hoàn thành", "check"],
  ["failed_jobs", "Job thất bại", "close"],
  ["accepted_signed_results", "Kết quả đã ký được chấp nhận", "file"],
  ["rejected_inbox_results", "Kết quả bị từ chối", "ban"],
  ["open_disputes", "Tranh chấp đang mở", "scale"],
] as const satisfies readonly [keyof AdminDashboardCounts, string, IconName][];

type MetricKey = typeof metrics[number][0];
type WorkerSummary = {
  id: string;
  displayName: string;
  listingCount: number;
  activeListingCount: number;
  gpuCount: number;
  availableGpuCount: number;
};
type AdminDetailData =
  | { kind: "workers"; items: WorkerSummary[] }
  | { kind: "listings"; items: Listing[] }
  | { kind: "jobs"; items: JobResponse[] }
  | { kind: "summary"; value: number; explanation: string };
type AdminDetailState =
  | { metric: MetricKey; status: "loading" }
  | { metric: MetricKey; status: "error" }
  | { metric: MetricKey; status: "ready"; data: AdminDetailData };

const jobStatusByMetric: Partial<Record<MetricKey, JobStatus>> = {
  queued_jobs: "QUEUED",
  running_jobs: "RUNNING",
  completed_jobs: "COMPLETED",
  failed_jobs: "FAILED",
};

const jobMetricLinks: Partial<Record<MetricKey, string>> = {
  queued_jobs: "#/jobs?status=QUEUED",
  running_jobs: "#/jobs?status=RUNNING",
  completed_jobs: "#/history?status=COMPLETED",
  failed_jobs: "#/history?status=FAILED",
};
async function readAllListings(api: ListingsApi, signal: AbortSignal): Promise<Listing[]> {
  const items: Listing[] = [];
  let cursor: string | undefined;
  const seen = new Set<string>();
  do {
    const page = await api.list({ scope: "all", limit: 100, ...(cursor ? { cursor } : {}) }, signal);
    items.push(...page.items);
    cursor = page.next_cursor ?? undefined;
    if (cursor && seen.has(cursor)) throw new Error("Listing cursor repeated");
    if (cursor) seen.add(cursor);
  } while (cursor);
  return items;
}

async function readAllJobs(api: JobsApi, status: JobStatus, signal: AbortSignal): Promise<JobResponse[]> {
  const items: JobResponse[] = [];
  let cursor: string | undefined;
  const seen = new Set<string>();
  do {
    const page = await api.listJobs({ scope: "all", status, limit: 100, ...(cursor ? { cursor } : {}) }, signal);
    items.push(...page.items);
    cursor = page.next_cursor ?? undefined;
    if (cursor && seen.has(cursor)) throw new Error("Job cursor repeated");
    if (cursor) seen.add(cursor);
  } while (cursor);
  return items;
}

async function readMetricDetail(
  metric: MetricKey,
  counts: AdminDashboardCounts,
  jobsApi: JobsApi | undefined,
  listingsApi: ListingsApi | undefined,
  signal: AbortSignal,
): Promise<AdminDetailData> {
  if (metric === "worker_count" || metric === "listing_count") {
    if (!listingsApi) throw new Error("Listing reader unavailable");
    const listings = await readAllListings(listingsApi, signal);
    if (metric === "listing_count") return { kind: "listings", items: listings };
    const workers = new Map<string, WorkerSummary>();
    for (const listing of listings) {
      const current = workers.get(listing.worker.id) ?? {
        id: listing.worker.id,
        displayName: listing.worker.display_name,
        listingCount: 0,
        activeListingCount: 0,
        gpuCount: 0,
        availableGpuCount: 0,
      };
      current.listingCount += 1;
      if (listing.status === "ACTIVE") current.activeListingCount += 1;
      current.gpuCount += listing.total_gpu_count;
      current.availableGpuCount += listing.available_gpu_count;
      workers.set(listing.worker.id, current);
    }
    return { kind: "workers", items: [...workers.values()].sort((a, b) => a.displayName.localeCompare(b.displayName, "vi")) };
  }

  const jobStatus = jobStatusByMetric[metric];
  if (jobStatus) {
    if (!jobsApi) throw new Error("Job reader unavailable");
    return { kind: "jobs", items: await readAllJobs(jobsApi, jobStatus, signal) };
  }

  const explanations: Partial<Record<MetricKey, string>> = {
    accepted_signed_results: "API quản trị hiện cung cấp tổng số kết quả đã chấp nhận; chưa có API danh sách chi tiết cho ô này.",
    rejected_inbox_results: "API quản trị hiện cung cấp tổng số kết quả bị từ chối; chưa có API danh sách chi tiết cho ô này.",
    open_disputes: "API quản trị hiện cung cấp tổng số tranh chấp đang mở; chưa có API danh sách tổng hợp cho ô này.",
  };
  return { kind: "summary", value: counts[metric], explanation: explanations[metric] ?? "Không có nguồn chi tiết khả dụng." };
}

type ChartItem = { label: string; value: number; tone: "brand" | "info" | "success" | "error" | "pending" };

const chartColor: Record<ChartItem["tone"], string> = {
  brand: "var(--fx-brand)",
  info: "var(--fx-info)",
  success: "var(--fx-success)",
  error: "var(--fx-error)",
  pending: "var(--fx-pending)",
};

function DonutChart({ items, label, unit }: { items: ChartItem[]; label: string; unit: string }) {
  const total = items.reduce((sum, item) => sum + item.value, 0);
  let cursor = 0;
  const gradient = total === 0
    ? "var(--fx-surface-soft) 0deg 360deg"
    : items.map((item) => {
      const start = cursor;
      cursor += (item.value / total) * 360;
      return `${chartColor[item.tone]} ${start}deg ${cursor}deg`;
    }).join(", ");

  return (
    <div className="fx-donut-layout">
      <div
        className="fx-donut"
        role="img"
        aria-label={`${label}. ${items.map(({ label: itemLabel, value }) => `${itemLabel}: ${formatCount(value)}`).join(", ")}. Tổng ${formatCount(total)} ${unit}.`}
        style={{ background: `conic-gradient(${gradient})` }}
      >
        <div className="fx-donut-hole"><strong>{formatCount(total)}</strong><span>{unit}</span></div>
      </div>
      <ul className="fx-chart-legend" aria-label={`${label} — chú giải`}>
        {items.map(({ label: itemLabel, value, tone }) => (
          <li key={itemLabel}>
            <span className={`fx-chart-dot fx-chart-dot--${tone}`} aria-hidden="true" />
            <span>{itemLabel}</span>
            <strong>{formatCount(value)}</strong>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ColumnChart({ items, label }: { items: ChartItem[]; label: string }) {
  const max = Math.max(1, ...items.map(({ value }) => value));
  return (
    <ul className="fx-column-chart" aria-label={label}>
      {items.map(({ label: itemLabel, value, tone }) => (
        <li key={itemLabel} aria-label={`${itemLabel}: ${formatCount(value)}`}>
          <strong>{formatCount(value)}</strong>
          <div className="fx-column-track" aria-hidden="true">
            <span className={`fx-column-fill fx-column-fill--${tone}`} style={{ height: `${(value / max) * 100}%` }} />
          </div>
          <span className="fx-column-label">{itemLabel}</span>
        </li>
      ))}
    </ul>
  );
}

function DashboardCharts({ counts, showJobColumns }: { counts: AdminDashboardCounts; showJobColumns: boolean }) {
  const jobStates: ChartItem[] = [
    { label: "Đang chờ", value: counts.queued_jobs, tone: "pending" },
    { label: "Đang chạy", value: counts.running_jobs, tone: "info" },
    { label: "Hoàn thành", value: counts.completed_jobs, tone: "success" },
    { label: "Thất bại", value: counts.failed_jobs, tone: "error" },
  ];
  const marketplace: ChartItem[] = [
    { label: "Worker", value: counts.worker_count, tone: "info" },
    { label: "Listing", value: counts.listing_count, tone: "brand" },
  ];
  const signedResults: ChartItem[] = [
    { label: "Kết quả được chấp nhận", value: counts.accepted_signed_results, tone: "success" },
    { label: "Kết quả bị từ chối", value: counts.rejected_inbox_results, tone: "error" },
  ];

  return (
    <section className="fx-chart-grid" aria-label="Biểu đồ số liệu hệ thống">
      <article className="fx-chart-panel">
        <div className="fx-chart-heading"><span className="fx-chart-mark fx-chart-mark--brand"><Icon name="activity" /></span><div><h2>Job theo trạng thái</h2><p>Tỷ trọng trong các Job còn lưu</p></div></div>
        <DonutChart items={jobStates} label="Tỷ trọng Job theo trạng thái" unit="Job" />
      </article>
      {showJobColumns && (
      <article className="fx-chart-panel">
        <div className="fx-chart-heading"><span className="fx-chart-mark fx-chart-mark--info"><Icon name="activity" /></span><div><h2>Job theo trạng thái</h2><p>So sánh số lượng từng nhóm</p></div></div>
        <ColumnChart items={jobStates} label="Biểu đồ cột số Job theo trạng thái" />
      </article>
      )}
      <article className="fx-chart-panel">
        <div className="fx-chart-heading"><span className="fx-chart-mark fx-chart-mark--info"><Icon name="chip" /></span><div><h2>Nguồn lực Marketplace</h2><p>Số Worker và Listing đang được ghi nhận</p></div></div>
        <ColumnChart items={marketplace} label="Biểu đồ cột số Worker và Listing" />
        <p className="fx-chart-note">Số Listing không đồng nghĩa với tổng GPU hoặc công suất đang rảnh.</p>
      </article>
      <article className="fx-chart-panel">
        <div className="fx-chart-heading"><span className="fx-chart-mark fx-chart-mark--success"><Icon name="file" /></span><div><h2>Kết quả và giám sát</h2><p>Kết quả ký được chấp nhận hoặc bị từ chối</p></div></div>
        <DonutChart items={signedResults} label="Tỷ trọng kết quả đã ký" unit="Kết quả" />
        <div className="fx-chart-disputes" aria-label={`Tranh chấp đang mở: ${formatCount(counts.open_disputes)}`}>
          <span>Tranh chấp đang mở</span>
          <span className="fx-chart-value" data-value={formatCount(counts.open_disputes)} aria-hidden="true" />
        </div>
      </article>
    </section>
  );
}

type Result = { revision: number; counts?: AdminDashboardCounts; failed: boolean };
type ReadinessResult = { revision: number; readiness?: ApiReadiness; failed: boolean };
type ReadinessReader = (signal?: AbortSignal) => Promise<ApiReadiness>;
const readinessLabels: Record<ApiReadinessComponent, { name: string; icon: IconName }> = {
  database: { name: "Database", icon: "database" },
  auth_schema: { name: "Lược đồ xác thực", icon: "shield" },
  callback_cleanup: { name: "Dọn dẹp callback", icon: "refresh" },
};
const readinessStates: Record<ApiReadinessState, { label: string; tone: StatusTone }> = {
  ok: { label: "Sẵn sàng", tone: "success" },
  unavailable: { label: "Không khả dụng", tone: "error" },
  unresolved: { label: "Chưa xác định", tone: "pending" },
};
/** No API reports these parts, so the API state must not be read as theirs. */
const unreported: { name: string; icon: IconName }[] = [
  { name: "Relay", icon: "activity" },
  { name: "Indexer", icon: "layers" },
  { name: "Storage", icon: "server" },
];

function displayTimestamp(value: string): string {
  const timestamp = new Date(value);
  return Number.isFinite(timestamp.getTime()) ? timestamp.toLocaleString("vi-VN") : "—";
}

const jobStatusLabel: Record<JobStatus, string> = {
  QUEUED: "Đang chờ",
  RUNNING: "Đang chạy",
  COMPLETED: "Hoàn thành",
  FAILED: "Thất bại",
  CANCELLED: "Đã hủy",
};

function jobStatusTone(status: JobStatus): StatusTone {
  if (status === "COMPLETED") return "success";
  if (status === "FAILED") return "error";
  if (status === "QUEUED" || status === "CANCELLED") return "pending";
  return "info";
}

function AdminMetricDetails({ state, title, onClose }: {
  state: AdminDetailState;
  title: string;
  onClose: () => void;
}) {
  return (
    <section id="admin-metric-detail" className="fx-admin-detail" role="region" aria-labelledby="admin-metric-detail-title">
      <SectionHeading icon="activity" title={title} id="admin-metric-detail-title">
        <button type="button" className="fx-button" onClick={onClose}>Đóng chi tiết</button>
      </SectionHeading>
      {state.status === "loading" && <p role="status">Đang tải danh sách…</p>}
      {state.status === "error" && <p role="alert">Không tải được dữ liệu chi tiết. Hãy đóng rồi mở lại ô thống kê.</p>}
      {state.status === "ready" && state.data.kind === "workers" && (
        <>
          <ul className="fx-admin-detail-list" aria-label="Danh sách Worker">
            {state.data.items.map((worker) => (
              <li key={worker.id}>
                <div>
                  <strong>{worker.displayName}</strong>
                  <small>{worker.listingCount} Listing · {worker.gpuCount} GPU · còn trống {worker.availableGpuCount}</small>
                </div>
                <StatusPill tone={worker.activeListingCount > 0 ? "success" : "pending"} dot>
                  {worker.activeListingCount > 0 ? "Có Listing nhận Job" : "Không có Listing đang nhận Job"}
                </StatusPill>
              </li>
            ))}
          </ul>
          {state.data.items.length === 0 && <p>Chưa có Worker nào được hiển thị qua Listing.</p>}
          <p className="fx-hint">Trạng thái ở đây được suy ra từ Listing; đây không phải trạng thái tài khoản Worker.</p>
        </>
      )}
      {state.status === "ready" && state.data.kind === "listings" && (
        <>
          <ul className="fx-admin-detail-list" aria-label="Danh sách Listing">
            {state.data.items.map((listing) => (
              <li key={listing.id}>
                <div>
                  <strong>{listing.gpu_model} · {listing.vram_gb} GB VRAM</strong>
                  <small>{listing.worker.display_name} · {listing.total_gpu_count} GPU · còn trống {listing.available_gpu_count}</small>
                </div>
                <StatusPill tone={listing.status === "ACTIVE" ? "success" : "pending"} dot>
                  {listing.status === "ACTIVE" ? "Đang nhận Job" : "Tạm dừng"}
                </StatusPill>
              </li>
            ))}
          </ul>
          {state.data.items.length === 0 && <p>Chưa có Listing.</p>}
        </>
      )}
      {state.status === "ready" && state.data.kind === "jobs" && (
        <>
          <ul className="fx-admin-detail-list" aria-label="Danh sách Job">
            {state.data.items.map((job) => {
              const title = getJobDisplayTitle(job);
              return (
                <li key={job.id}>
                  <div>
                    <a className={title ? "fx-job-title" : "fx-id"} href={`#/jobs/${job.id}`} aria-label={title ? `Xem chi tiết: ${title}` : undefined}>{title ?? job.id}</a>
                    <small>{job.gpu_count} GPU · {job.duration_seconds} giây · gửi {displayTimestamp(job.submitted_at)}</small>
                    {job.failure_reason && <small>Lý do: {job.failure_reason}</small>}
                  </div>
                  <StatusPill tone={jobStatusTone(job.status)} dot>{jobStatusLabel[job.status]}</StatusPill>
                </li>
              );
            })}
          </ul>
          {state.data.items.length === 0 && <p>Không có Job ở trạng thái này.</p>}
        </>
      )}
      {state.status === "ready" && state.data.kind === "summary" && (
        <div className="fx-admin-detail-summary">
          <strong>{formatCount(state.data.value)}</strong>
          <p>{state.data.value === 0 ? "Hiện không có bản ghi trong nhóm này." : state.data.explanation}</p>
          {state.data.value === 0 && <p className="fx-hint">{state.data.explanation}</p>}
        </div>
      )}
    </section>
  );
}

export function AdminDashboard({ api, readinessApi, demoAccountsApi, jobsApi, listingsApi, activeJobsOnly = false }: {
  api: AdminDashboardApi;
  readinessApi: ReadinessReader;
  demoAccountsApi?: LocalDemoAccountsApi;
  jobsApi?: JobsApi;
  listingsApi?: ListingsApi;
  activeJobsOnly?: boolean;
}) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<Result | null>(null);
  const revisionRef = useRef(revision);
  revisionRef.current = revision;
  const current = result?.revision === revision ? result : null;
  const counts = current?.counts;
  const [readinessRevision, setReadinessRevision] = useState(0);
  const [readinessResult, setReadinessResult] = useState<ReadinessResult | null>(null);
  const readinessRevisionRef = useRef(readinessRevision);
  readinessRevisionRef.current = readinessRevision;
  const currentReadiness = readinessResult?.revision === readinessRevision ? readinessResult : null;
  const [selectedMetric, setSelectedMetric] = useState<MetricKey | null>(null);
  const [detailState, setDetailState] = useState<AdminDetailState | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const expectedRevision = revision;
    api.read(controller.signal)
      .then((counts) => {
        if (!controller.signal.aborted && revisionRef.current === expectedRevision) {
          setResult({ revision: expectedRevision, counts, failed: false });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted && revisionRef.current === expectedRevision) {
          setResult({ revision: expectedRevision, failed: true });
        }
      });
    return () => controller.abort();
  }, [api, revision]);

  useEffect(() => {
    const controller = new AbortController();
    const expectedRevision = readinessRevision;
    readinessApi(controller.signal)
      .then((readiness) => {
        if (!controller.signal.aborted && readinessRevisionRef.current === expectedRevision) {
          setReadinessResult({ revision: expectedRevision, readiness, failed: false });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted && readinessRevisionRef.current === expectedRevision) {
          setReadinessResult({ revision: expectedRevision, failed: true });
        }
      });
    return () => controller.abort();
  }, [readinessApi, readinessRevision]);

  useEffect(() => {
    if (!selectedMetric || !counts) {
      setDetailState(null);
      return;
    }
    const controller = new AbortController();
    const metric = selectedMetric;
    setDetailState({ metric, status: "loading" });
    readMetricDetail(metric, counts, jobsApi, listingsApi, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setDetailState({ metric, status: "ready", data });
      })
      .catch(() => {
        if (!controller.signal.aborted) setDetailState({ metric, status: "error" });
      });
    return () => controller.abort();
  }, [selectedMetric, counts, jobsApi, listingsApi]);

  return (
    <div className="fx-dashboard">
      <PageIntro
        crumbs={["Admin", "Tổng quan"]}
        title="Tổng quan"
        description="Theo dõi hoạt động Marketplace và quản lý tài khoản trong demo local."
        actions={<button type="button" className="fx-button fx-button--primary" onClick={() => setRevision((value) => value + 1)}><Icon name="refresh" />Làm mới số liệu</button>}
      />
      {!current && <p role="status">Đang tải số liệu quản trị…</p>}
      {current?.failed && (
        <div className="fx-alert" role="alert">
          <p>Số liệu tổng quan tạm thời chưa khả dụng.</p>
          <button type="button" className="fx-button" onClick={() => setRevision((value) => value + 1)}>Thử lại</button>
        </div>
      )}
      {counts && (
        <>
          <div className="fx-stats" role="group" aria-label="Số liệu tổng hợp của hệ thống">
            {metrics.map(([key, label, icon]) => (
              <StatCard
                testId="admin-dashboard-count"
                key={key}
                icon={icon}
                label={label}
                href={activeJobsOnly ? jobMetricLinks[key] : undefined}
                value={formatCount(counts[key])}
                onClick={() => setSelectedMetric((currentMetric) => currentMetric === key ? null : key)}
                selected={selectedMetric === key}
              />
            ))}
          </div>
          {selectedMetric && detailState?.metric === selectedMetric && (
            <AdminMetricDetails
              state={detailState}
              title={metrics.find(([key]) => key === selectedMetric)?.[1] ?? "Chi tiết số liệu"}
              onClose={() => setSelectedMetric(null)}
            />
          )}
          <DashboardCharts counts={counts} showJobColumns={!activeJobsOnly} />
          <p className="fx-hint">Biểu đồ phản ánh snapshot số liệu hiện có; không biểu thị xu hướng theo thời gian. Số Job hoàn thành và thất bại tính trên các Job còn lưu.</p>
        </>
      )}
      <Surface>
        <SectionHeading icon="server" title="Sẵn sàng hệ thống">
          <button type="button" className="fx-button" onClick={() => setReadinessRevision((value) => value + 1)}>
            <Icon name="refresh" />Làm mới trạng thái
          </button>
        </SectionHeading>
        {!currentReadiness && <p role="status">Đang tải trạng thái API…</p>}
        {currentReadiness?.failed && (
          <div className="fx-alert" role="alert" aria-label="Không đọc được trạng thái API">
            <p>Thông tin sẵn sàng tạm thời chưa khả dụng.</p>
            <button type="button" className="fx-button" onClick={() => setReadinessRevision((value) => value + 1)}>
              Thử lại trạng thái
            </button>
          </div>
        )}
        {currentReadiness?.readiness && (
          <div aria-live="polite">
            <p role="status">
              {currentReadiness.readiness.status === "ready" ? "API báo sẵn sàng." : "API báo chưa sẵn sàng."}
            </p>
            <ul className="fx-components" aria-label="Thành phần API có báo trạng thái">
              {Object.entries(currentReadiness.readiness.components).map(([component, state]) => {
                const { name, icon } = readinessLabels[component as ApiReadinessComponent];
                return (
                  <li key={component}>
                    <Icon name={icon} />
                    <div><strong>{name}</strong><StatusPill tone={readinessStates[state].tone} dot>{readinessStates[state].label}</StatusPill></div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        <ul className="fx-components" aria-label="Thành phần chưa có nguồn trạng thái">
          {unreported.map(({ name, icon }) => (
            <li key={name}>
              <Icon name={icon} />
              <div><strong>{name}</strong><StatusPill dot>Chưa có nguồn dữ liệu</StatusPill></div>
            </li>
          ))}
        </ul>
      </Surface>
      <Notice>Trạng thái của API không suy ra Relay, Indexer hay Storage.</Notice>
      {demoAccountsApi && <LocalDemoAccountsPanel api={demoAccountsApi} />}
    </div>
  );
}
