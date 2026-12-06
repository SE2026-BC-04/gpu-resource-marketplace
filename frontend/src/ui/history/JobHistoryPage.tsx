import { useEffect, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import { jobsScopeForRole, JobsApiError } from "../../api/jobs";
import type { JobResponse, JobsApi } from "../../api/jobs";
import { JobStatusBadge } from "../jobs/JobsPage";
import { PageIntro, Surface } from "../design-system/components";
import "./job-history.css";

const HISTORY_STATUSES = ["COMPLETED", "FAILED", "CANCELLED"] as const;
type HistoryFilter = "all" | typeof HISTORY_STATUSES[number];
type LoadedPages = { queryKey: string; jobs: JobResponse[] };
type PageResult = { requestKey: string; nextCursor: string | null; error: unknown | null };

const statusOptions: Record<HistoryFilter, string> = {
  all: "All history",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};

function safeError(error: unknown): string {
  if (error instanceof JobsApiError) return error.message;
  return "Job history could not be loaded. Please try again.";
}

export function JobHistoryPage({ api, user }: { api: JobsApi; user: AuthUser }) {
  const [filter, setFilter] = useState<HistoryFilter>("all");
  const [search, setSearch] = useState("");
  const [cursor, setCursor] = useState<string | undefined>();
  const [reload, setReload] = useState(0);
  const queryKey = JSON.stringify([user.id, user.role, filter]);
  const requestKey = JSON.stringify([queryKey, cursor ?? null, reload]);
  const requestKeyRef = useRef(requestKey);
  const [loaded, setLoaded] = useState<LoadedPages>({ queryKey: "", jobs: [] });
  const [pageResult, setPageResult] = useState<PageResult | null>(null);
  requestKeyRef.current = requestKey;
  const jobs = loaded.queryKey === queryKey ? loaded.jobs : [];
  const result = pageResult?.requestKey === requestKey ? pageResult : null;
  const loading = result === null;
  const terminalJobs = jobs.filter((job) => HISTORY_STATUSES.includes(job.status as typeof HISTORY_STATUSES[number]));
  const matchingJobs = terminalJobs.filter((job) => job.id.toLowerCase().includes(search.trim().toLowerCase()));

  useEffect(() => {
    const controller = new AbortController();
    const expectedRequest = requestKey;
    const expectedQuery = queryKey;
    api.listJobs({
      scope: jobsScopeForRole(user.role),
      limit: 20,
      ...(filter === "all" ? {} : { status: filter }),
      ...(cursor === undefined ? {} : { cursor }),
    }, controller.signal)
      .then((page) => {
        if (controller.signal.aborted || requestKeyRef.current !== expectedRequest) return;
        setLoaded((previous) => {
          const current = previous.queryKey === expectedQuery ? previous.jobs : [];
          const combined = cursor === undefined ? page.items : [...current, ...page.items];
          const unique = new Map(combined.map((job) => [job.id, job]));
          return { queryKey: expectedQuery, jobs: [...unique.values()] };
        });
        setPageResult({ requestKey: expectedRequest, nextCursor: page.next_cursor, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && requestKeyRef.current === expectedRequest) {
          setPageResult({ requestKey: expectedRequest, nextCursor: null, error });
        }
      });
    return () => controller.abort();
  }, [api, user.id, user.role, filter, cursor, reload, queryKey, requestKey]);

  function changeFilter(value: HistoryFilter) {
    setFilter(value);
    setCursor(undefined);
    setLoaded({ queryKey: JSON.stringify([user.id, user.role, value]), jobs: [] });
    setPageResult(null);
  }

  function retry() {
    if (pageResult?.error instanceof JobsApiError && pageResult.error.code === "INVALID_CURSOR") {
      setCursor(undefined);
      setLoaded({ queryKey, jobs: [] });
    }
    setReload((value) => value + 1);
  }

  return (
    <div className="job-history">
      <PageIntro
        eyebrow={user.role === "CLIENT" ? "Your Jobs" : user.role === "WORKER" ? "Assigned Jobs" : "Authorized Jobs"}
        title="Job History"
        description="Review completed, failed and cancelled Jobs visible to your signed-in role."
        actions={<a className="fx-action-link" href="#/jobs">Open Jobs</a>}
      />

      <Surface className="job-history__panel">
        <div className="job-history__toolbar">
          <label>
            Status
            <select aria-label="Filter history by status" value={filter} onChange={(event) => changeFilter(event.target.value as HistoryFilter)}>
              {(Object.keys(statusOptions) as HistoryFilter[]).map((value) => <option key={value} value={value}>{statusOptions[value]}</option>)}
            </select>
          </label>
          <label className="job-history__search">
            Search loaded Job IDs
            <input aria-label="Search loaded Job IDs" type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Paste a visible Job ID" />
          </label>
        </div>
        <p className="job-history__scope">Search and the All history view apply to loaded results. Status filters use the Jobs API.</p>

        {result && result.error !== null && (
          <div role="alert" className="job-history__error">
            <span>{safeError(result.error)}</span>
            <button type="button" onClick={retry}>{result.error instanceof JobsApiError && result.error.code === "INVALID_CURSOR" ? "Restart from first page" : "Retry history"}</button>
          </div>
        )}
        {loading && <p role="status">Loading Job history…</p>}
        {!loading && result?.error === null && matchingJobs.length === 0 && (
          <p className="job-history__empty">{terminalJobs.length === 0
            ? "No completed, failed or cancelled Jobs are in the loaded results."
            : "No loaded Job IDs match this search."}</p>
        )}
        {matchingJobs.length > 0 && (
          <ul className="job-history__list" aria-label="Job history results">
            {matchingJobs.map((job) => (
              <li key={job.id}>
                <div className="job-history__identity">
                  <a href={`#/jobs/${job.id}`} aria-label={`View details for Job ${job.id}`}>{job.id}</a>
                  <span>Listing {job.listing_id}</span>
                </div>
                <div className="job-history__meta">
                  <JobStatusBadge status={job.status} />
                  <span>{job.gpu_count} GPU · {job.duration_seconds}s</span>
                  <time dateTime={job.terminal_at ?? job.submitted_at}>{new Date(job.terminal_at ?? job.submitted_at).toLocaleString()}</time>
                </div>
              </li>
            ))}
          </ul>
        )}

        <div className="job-history__footer">
          <span>{terminalJobs.length} terminal Jobs loaded</span>
          <button
            type="button"
            disabled={loading || !result?.nextCursor}
            onClick={() => setCursor(result?.nextCursor ?? undefined)}
          >Load more history</button>
        </div>
      </Surface>
    </div>
  );
}
