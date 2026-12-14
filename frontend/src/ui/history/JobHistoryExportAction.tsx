import { useEffect, useMemo, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import { createJobsApi, jobsScopeForRole, JobsApiError } from "../../api/jobs";
import type { JobResponse } from "../../api/jobs";
import type { SessionStore } from "../../api/session";
import { downloadJobHistoryCsv } from "./jobHistoryExport";

const HISTORY_STATUSES = new Set<JobResponse["status"]>(["COMPLETED", "FAILED", "CANCELLED"]);

type ExportState =
  | { status: "idle" | "cancelled"; pages: number; jobs: number }
  | { status: "loading"; pages: number; jobs: number }
  | { status: "done"; count: number }
  | { status: "error"; message: string };

export function JobHistoryExportAction({ session, user }: { session: SessionStore; user: AuthUser }) {
  if (user.role !== "CLIENT") return null;
  return <ClientJobHistoryExportAction session={session} user={user} />;
}

function ClientJobHistoryExportAction({ session, user }: { session: SessionStore; user: AuthUser }) {
  const api = useMemo(() => createJobsApi(session), [session]);
  const [state, setState] = useState<ExportState>({ status: "idle", pages: 0, jobs: 0 });
  const activeRequest = useRef<AbortController | null>(null);

  useEffect(() => () => activeRequest.current?.abort(), []);

  async function exportHistory() {
    const controller = new AbortController();
    activeRequest.current = controller;
    const { signal } = controller;
    const jobs = new Map<string, JobResponse>();
    const seenCursors = new Set<string>();
    let cursor: string | undefined;
    let pages = 0;
    setState({ status: "loading", pages, jobs: 0 });

    try {
      while (true) {
        const page = await api.listJobs({
          scope: jobsScopeForRole(user.role),
          limit: 100,
          ...(cursor === undefined ? {} : { cursor }),
        }, signal);
        if (signal.aborted) return;
        pages += 1;
        for (const job of page.items) {
          if (HISTORY_STATUSES.has(job.status)) jobs.set(job.id, job);
        }
        setState({ status: "loading", pages, jobs: jobs.size });

        if (page.next_cursor === null) break;
        if (seenCursors.has(page.next_cursor)) throw new Error("The Jobs API repeated a history cursor.");
        seenCursors.add(page.next_cursor);
        cursor = page.next_cursor;
      }

      if (signal.aborted) return;
      const rows = [...jobs.values()];
      if (rows.length > 0) downloadJobHistoryCsv(rows);
      setState({ status: "done", count: rows.length });
    } catch (error) {
      if (signal.aborted) return;
      setState({
        status: "error",
        message: error instanceof JobsApiError ? error.message : "Job history could not be exported. Please try again.",
      });
    } finally {
      if (activeRequest.current === controller) activeRequest.current = null;
    }
  }

  function cancelExport() {
    activeRequest.current?.abort();
    activeRequest.current = null;
    setState({ status: "cancelled", pages: 0, jobs: 0 });
  }

  return (
    <section className="fx-history-export" aria-label="Job history export">
      <button type="button" disabled={state.status === "loading"} onClick={exportHistory}>
        {state.status === "loading" ? "Preparing Job history…" : "Export Job History (CSV)"}
      </button>
      {state.status === "loading" && (
        <>
          <p role="status">Loading page {state.pages + 1}; {state.jobs} terminal Jobs collected. No file is created until every page loads.</p>
          <button className="fx-history-export__cancel" type="button" onClick={cancelExport}>Cancel export</button>
        </>
      )}
      {state.status === "done" && <p role="status">{state.count === 0 ? "No terminal Jobs to export." : `Exported ${state.count} terminal Jobs.`}</p>}
      {state.status === "cancelled" && <p role="status">Export canceled. No file was created.</p>}
      {state.status === "error" && <p role="alert">{state.message}</p>}
    </section>
  );
}
