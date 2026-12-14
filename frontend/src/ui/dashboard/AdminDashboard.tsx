import { useEffect, useRef, useState } from "react";

import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
import type { ApiReadiness, ApiReadinessComponent } from "../../api/client";
import { PageIntro, Surface } from "../design-system/components";
import "./admin-dashboard.css";

const metrics = [
  ["worker_count", "Workers"],
  ["listing_count", "GPU Listings"],
  ["queued_jobs", "Queued Jobs"],
  ["running_jobs", "Running Jobs"],
  ["completed_jobs", "Completed Jobs"],
  ["failed_jobs", "Failed Jobs"],
  ["accepted_signed_results", "Accepted Signed Results"],
  ["rejected_inbox_results", "Rejected Inbox Results"],
  ["open_disputes", "Open Disputes"],
] as const satisfies readonly [keyof AdminDashboardCounts, string][];

type Result = { revision: number; counts?: AdminDashboardCounts; failed: boolean };
type ReadinessResult = { revision: number; readiness?: ApiReadiness; failed: boolean };
type ReadinessReader = (signal?: AbortSignal) => Promise<ApiReadiness>;
const formatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const readinessLabels: Record<ApiReadinessComponent, string> = {
  database: "Database",
  auth_schema: "Authentication schema",
  callback_cleanup: "Callback cleanup",
};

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
    <div className="admin-dashboard">
      <PageIntro
        eyebrow="Administration"
        title="Admin Dashboard"
        description="A read-only snapshot of the approved marketplace totals."
      />
      <Surface className="admin-dashboard__surface">
        <header className="admin-dashboard__heading">
          <div>
            <p className="fx-eyebrow">Current snapshot</p>
            <h2>Marketplace totals</h2>
          </div>
          <button type="button" onClick={() => setRevision((value) => value + 1)}>Refresh counts</button>
        </header>
        {!current && <p role="status">Loading Admin dashboard…</p>}
        {current?.failed && (
          <div className="admin-dashboard__error" role="alert">
            <p>Dashboard data is temporarily unavailable.</p>
            <button type="button" onClick={() => setRevision((value) => value + 1)}>Retry</button>
          </div>
        )}
        {counts && (
          <>
            <div className="admin-dashboard__metrics" role="group" aria-label="Admin aggregate counts">
              {metrics.map(([key, label]) => (
                <article className="admin-dashboard__metric" data-testid="admin-dashboard-count" key={key}>
                  <span>{label}</span>
                  <strong>{formatter.format(counts[key])}</strong>
                </article>
              ))}
            </div>
            <p className="admin-dashboard__note">
              Completed and failed counts reflect retained Job rows, not lifetime totals.
            </p>
          </>
        )}
      </Surface>
      <Surface className="admin-dashboard__surface admin-dashboard__readiness">
        <header className="admin-dashboard__heading">
          <div>
            <p className="fx-eyebrow">Operational status</p>
            <h2>API readiness</h2>
          </div>
          <button type="button" onClick={() => setReadinessRevision((value) => value + 1)}>
            Refresh readiness
          </button>
        </header>
        {!currentReadiness && <p role="status">Loading API readiness…</p>}
        {currentReadiness?.failed && (
          <div role="alert" aria-label="API readiness unavailable">
            <p>Readiness information is temporarily unavailable.</p>
            <button type="button" onClick={() => setReadinessRevision((value) => value + 1)}>
              Retry readiness
            </button>
          </div>
        )}
        {currentReadiness?.readiness && (
          <div aria-live="polite">
            <p role="status">
              {currentReadiness.readiness.status === "ready" ? "API reports ready." : "API reports not ready."}
            </p>
            <ul className="admin-dashboard__readiness-list">
              {Object.entries(currentReadiness.readiness.components).map(([component, state]) => (
                <li key={component}>
                  {readinessLabels[component as ApiReadinessComponent]}: {state}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Surface>
    </div>
  );
}
