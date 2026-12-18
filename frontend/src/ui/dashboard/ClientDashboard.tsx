import { useEffect, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import { jobsScopeForRole, JobsApiError, JOB_STATUSES } from "../../api/jobs";
import type { JobResponse, JobsApi, JobStatus } from "../../api/jobs";
import { JobStatusBadge, safeJobErrorMessage } from "../jobs/JobsPage";
import { PageIntro, Surface } from "../design-system/components";
import "./client-dashboard.css";

const statusLabels: Record<JobStatus, string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};

type DashboardResult = {
  requestKey: string;
  jobs: JobResponse[];
  error: unknown | null;
};

function errorMessage(error: unknown): string {
  if (error instanceof JobsApiError) return safeJobErrorMessage(error);
  return "Jobs could not be loaded. Please try again.";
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
    <div className="client-dashboard">
      <PageIntro
        eyebrow="Your workspace"
        title="Client Dashboard"
        description="A current snapshot of your Jobs and shortcuts to the marketplace workspace."
        actions={<a className="fx-action-link fx-action-link--primary" href="#/listings">Browse GPU Listings</a>}
      />

      <nav className="client-dashboard__actions" aria-label="Quick navigation">
        <a className="fx-action-link" href="#/jobs">View Jobs</a>
        <a className="fx-action-link" href="#/history">View Job History</a>
      </nav>

      <Surface className="client-dashboard__summary">
        <div className="client-dashboard__section-heading">
          <div>
            <p className="fx-eyebrow">Live API snapshot</p>
            <h2>Job status</h2>
          </div>
          <div className="client-dashboard__snapshot-actions">
            {currentResult?.error === null && <span className="client-dashboard__scope">Loaded results only</span>}
            <button
              type="button"
              className="client-dashboard__refresh"
              disabled={!currentResult || currentResult.error !== null}
              onClick={() => setReload((version) => version + 1)}
            >Refresh Jobs</button>
          </div>
        </div>

        {!currentResult && <p role="status">Loading your Jobs…</p>}
        {currentResult && currentResult.error !== null && (
          <div className="client-dashboard__error" role="alert">
            <p>{errorMessage(currentResult.error)}</p>
            <button type="button" onClick={() => setReload((version) => version + 1)}>Retry Jobs</button>
          </div>
        )}
        {currentResult?.error === null && (
          <>
            <div className="client-dashboard__metrics" role="group" aria-label="Loaded Job status counts">
              {JOB_STATUSES.map((status) => (
                <div className="client-dashboard__metric" key={status}>
                  <span>{statusLabels[status]}</span>
                  <strong>{counts[status]}</strong>
                </div>
              ))}
            </div>
            <p className="client-dashboard__scope-note">
              Counts reflect only the {jobs.length} Jobs loaded in this snapshot. More Jobs may be available.
            </p>
            <div className="client-dashboard__activity-heading">
              <h3>Recent Jobs</h3>
              <a href="#/jobs">Open full list</a>
            </div>
            {jobs.length === 0 ? (
              <p className="client-dashboard__empty">No Jobs are available in this view yet.</p>
            ) : (
              <ul className="client-dashboard__activity" aria-label="Recent Jobs">
                {jobs.slice(0, 5).map((job) => (
                  <li key={job.id}>
                    <div className="client-dashboard__activity-main">
                      <a href={`#/jobs/${job.id}`} aria-label={`Open details for Job ${job.id}`}>{job.id}</a>
                      <span>Listing {job.listing_id}</span>
                    </div>
                    <div className="client-dashboard__activity-meta">
                      <JobStatusBadge status={job.status} />
                      <time dateTime={job.submitted_at}>{new Date(job.submitted_at).toLocaleString()}</time>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </Surface>
    </div>
  );
}
