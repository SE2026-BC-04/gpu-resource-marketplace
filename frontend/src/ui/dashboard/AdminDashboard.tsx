import { useEffect, useRef, useState } from "react";

import type { AdminDashboardApi, AdminDashboardCounts } from "../../api/adminDashboard";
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
const formatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function AdminDashboard({ api }: { api: AdminDashboardApi }) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<Result | null>(null);
  const revisionRef = useRef(revision);
  revisionRef.current = revision;
  const current = result?.revision === revision ? result : null;
  const counts = current?.counts;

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
          <button type="button" onClick={() => setRevision((value) => value + 1)}>Refresh</button>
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
    </div>
  );
}
