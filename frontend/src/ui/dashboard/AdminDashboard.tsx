import { useEffect, useRef, useState } from "react";

import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
import type { ApiReadiness, ApiReadinessComponent, ApiReadinessState } from "../../api/client";
import { Notice, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import type { StatusTone } from "../design-system/components";
import { formatCount } from "../design-system/format";
import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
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

export function AdminDashboard({ api, readinessApi }: { api: AdminDashboardApi; readinessApi: ReadinessReader }) {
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

  return (
    <div className="fx-dashboard">
      <PageIntro
        crumbs={["Admin", "Tổng quan"]}
        title="Tổng quan"
        description="Tình trạng tổng thể của Foxism GPU Marketplace, chỉ xem."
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
              <StatCard testId="admin-dashboard-count" key={key} icon={icon} label={label} value={formatCount(counts[key])} />
            ))}
          </div>
          <p className="fx-hint">Số Job hoàn thành và thất bại tính trên các Job còn lưu, không phải tổng từ trước tới nay.</p>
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
    </div>
  );
}
