import { useEffect, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import type { LocalWalletOverview } from "../../api/walletPayment";
import { jobsScopeForRole, JobsApiError, JOB_STATUSES } from "../../api/jobs";
import type { JobResponse, JobsApi, JobStatus } from "../../api/jobs";
import { JobStatusBadge, safeJobErrorMessage } from "../jobs/JobsPage";
import { getJobDisplayTitle } from "../jobs/localJobLabels";
import { jobStatusLabels } from "../jobs/labels";
import { EmptyState, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import { formatDateTime, formatFxToken } from "../design-system/format";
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

type ReadWallet = (signal: AbortSignal) => Promise<LocalWalletOverview | null>;
type WalletResult =
  | { status: "loading" | "unlinked" | "error" }
  | { status: "ready"; wallet: LocalWalletOverview };

function ClientWalletCard({ readWallet }: { readWallet?: ReadWallet }) {
  const [result, setResult] = useState<WalletResult>({ status: "loading" });
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!readWallet) return;
    const controller = new AbortController();
    readWallet(controller.signal).then(
      (wallet) => {
        if (!controller.signal.aborted) setResult(wallet ? { status: "ready", wallet } : { status: "unlinked" });
      },
      () => {
        if (!controller.signal.aborted) setResult({ status: "error" });
      },
    );
    return () => controller.abort();
  }, [readWallet, reload]);

  const status = readWallet ? result.status : "disabled";
  const labels = {
    disabled: "Chưa bật", loading: "Đang kiểm tra", unlinked: "Chưa liên kết",
    error: "Tạm gián đoạn", ready: "Đã liên kết",
  } as const;

  return (
    <Surface aria-label="Ví và thanh toán">
      <SectionHeading icon="wallet" title="Ví và thanh toán">
        <StatusPill tone={status === "ready" ? "success" : status === "error" ? "error" : "neutral"}>{labels[status]}</StatusPill>
      </SectionHeading>
      {status === "disabled" && <p className="fx-hint">Thanh toán FXTC chưa bật trong phiên bản này.</p>}
      {status === "loading" && <p className="fx-hint" role="status">Đang đọc trạng thái ví từ Anvil.</p>}
      {status === "unlinked" && <p className="fx-hint">Mở <strong>Ví local</strong> trên thanh đầu trang để liên kết ví Anvil.</p>}
      {status === "error" && <p className="fx-hint" role="status">Chưa tải được số dư FXTC. Bạn có thể thử lại.</p>}
      {readWallet && result.status === "ready" && (
        <div className="fx-client-wallet-balance">
          <span className="fx-hint">Số dư khả dụng</span>
          <strong>{formatFxToken(result.wallet.balanceBaseUnits).replace(".", ",")} FXTC</strong>
          <span className="fx-id" title={result.wallet.address}>
            {result.wallet.address.slice(0, 8)}…{result.wallet.address.slice(-6)} · Anvil local
          </span>
        </div>
      )}
      {readWallet && (
        <div className="fx-client-wallet-actions">
          {status === "ready" && <a className="fx-text-link" href="#/jobs">Thuê GPU<Icon name="arrow" /></a>}
          <button className="fx-button" type="button" disabled={status === "loading"} onClick={() => {
            setResult({ status: "loading" });
            setReload((version) => version + 1);
          }}><Icon name="refresh" />Làm mới ví</button>
        </div>
      )}
    </Surface>
  );
}
export function ClientDashboard({ api, user, readWallet }: { api: JobsApi; user: AuthUser; readWallet?: ReadWallet }) {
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
            <SectionHeading icon="briefcase" title="Lượt thuê gần đây">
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
              <ul className="fx-rows fx-job-rows" aria-label="Lượt thuê gần đây">
                {jobs.slice(0, 5).map((job) => {
                  const title = getJobDisplayTitle(job);
                  return (
                    <li key={job.id}>
                      <span>
                        <a className={title ? "fx-job-title" : "fx-id"} href={`#/jobs/${job.id}`} aria-label={title ? `Xem chi tiết: ${title}` : `Xem chi tiết Job ${job.id}`}>{title ?? job.id}</a>
                        {!title && <small className="fx-id">Listing {job.listing_id}</small>}
                      </span>
                      <JobStatusBadge status={job.status} />
                      <time dateTime={job.submitted_at}>{formatDateTime(job.submitted_at)}</time>
                      <small>{job.gpu_count} GPU</small>
                    </li>
                  );
                })}
              </ul>
            ))}
            <a className="fx-text-link" href="#/jobs">Xem các lượt thuê<Icon name="arrow" /></a>
          </Surface>
        </div>
        <div>
          <ClientWalletCard key={user.id} readWallet={readWallet} />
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
