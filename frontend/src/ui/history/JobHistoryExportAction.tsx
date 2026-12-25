import { useEffect, useMemo, useRef, useState } from "react";

import type { AuthUser } from "../../api/auth";
import { createJobsApi, jobsScopeForRole, JobsApiError } from "../../api/jobs";
import type { JobResponse } from "../../api/jobs";
import type { SessionStore } from "../../api/session";
import { Icon } from "../design-system/icons";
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
        message: error instanceof JobsApiError ? error.message : "Không xuất được lịch sử Job. Hãy thử lại.",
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
    <section className="fx-history-export" aria-label="Xuất lịch sử Job">
      <button type="button" className="fx-button" disabled={state.status === "loading"} onClick={exportHistory}>
        <Icon name="download" />{state.status === "loading" ? "Đang chuẩn bị lịch sử Job…" : "Xuất CSV"}
      </button>
      {state.status === "loading" && (
        <>
          <p role="status">Đang tải trang {state.pages + 1}; đã gom {state.jobs} Job đã kết thúc. Chỉ tạo tệp khi mọi trang đã tải xong.</p>
          <button className="fx-button" type="button" onClick={cancelExport}>Hủy xuất</button>
        </>
      )}
      {state.status === "done" && <p role="status">{state.count === 0 ? "Không có Job đã kết thúc để xuất." : `Đã xuất ${state.count} Job đã kết thúc.`}</p>}
      {state.status === "cancelled" && <p role="status">Đã hủy xuất. Không tạo tệp nào.</p>}
      {state.status === "error" && <p role="alert">{state.message}</p>}
    </section>
  );
}
