import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import type { AuthUser } from "../../api/auth";
import { jobsScopeForRole, JobsApiError } from "../../api/jobs";
import type { JobResponse, JobsApi } from "../../api/jobs";
import { DisputesApiError } from "../../api/disputes";
import type { DisputeReadResponse, DisputesApi } from "../../api/disputes";
import { JobStatusBadge } from "../jobs/JobsPage";
import { demoJobNamesEnabled, getJobDisplayTitle } from "../jobs/localJobLabels";
import { EmptyState, Notice, PageIntro, Surface } from "../design-system/components";
import { formatDateTime } from "../design-system/format";
import { Icon } from "../design-system/icons";
import { ROLE_NAMES } from "../shell/routes";
import "./job-history.css";

const HISTORY_STATUSES = ["COMPLETED", "FAILED", "CANCELLED"] as const;
type HistoryFilter = "all" | typeof HISTORY_STATUSES[number];
type LoadedPages = { queryKey: string; jobs: JobResponse[] };
type PageResult = { requestKey: string; nextCursor: string | null; error: unknown | null };
type DisputeLookup = { jobId: string; generation: number; ownerId: string; initial?: DisputeReadResponse };
type DisputeResult = { requestKey: string; dispute: DisputeReadResponse | null; error: unknown | null };
type DisputeFilingState = {
  jobId: string;
  ownerId: string;
  pending: boolean;
  retryBlocked: boolean;
  outcomeUnknown: boolean;
  error: unknown | null;
};

const statusOptions: Record<HistoryFilter, string> = {
  all: "Tất cả Job đã kết thúc",
  COMPLETED: "Hoàn thành",
  FAILED: "Thất bại",
  CANCELLED: "Đã hủy",
};

function safeError(error: unknown): string {
  if (error instanceof JobsApiError) return error.message;
  return "Không tải được lịch sử Job. Hãy thử lại.";
}

function safeDisputeError(error: unknown): string {
  if (error instanceof DisputesApiError) return error.message;
  return "Không tải được trạng thái tranh chấp. Hãy thử lại.";
}

function safeFilingError(error: unknown): string {
  if (error instanceof DisputesApiError) return error.message;
  return "Chưa xác nhận được việc gửi tranh chấp.";
}

const disputeStatusLabels = { OPEN: "Đang mở", RESOLVED: "Đã giải quyết" } as const;
const disputeDecisionLabels = { UPHELD: "Chấp nhận", REJECTED: "Bác bỏ" } as const;

export function JobHistoryPage({ api, disputesApi, user, exportAction, initialFilter = "all" }: { api: JobsApi; disputesApi: DisputesApi; user: AuthUser; exportAction?: ReactNode; initialFilter?: HistoryFilter }) {
  const [filter, setFilter] = useState<HistoryFilter>(initialFilter);
  const [search, setSearch] = useState("");
  const [cursor, setCursor] = useState<string | undefined>();
  const [reload, setReload] = useState(0);
  const queryKey = JSON.stringify([user.id, user.role, filter]);
  const requestKey = JSON.stringify([queryKey, cursor ?? null, reload]);
  const requestKeyRef = useRef(requestKey);
  const [loaded, setLoaded] = useState<LoadedPages>({ queryKey: "", jobs: [] });
  const [pageResult, setPageResult] = useState<PageResult | null>(null);
  const [disputeLookup, setDisputeLookup] = useState<DisputeLookup | null>(null);
  const [disputeResult, setDisputeResult] = useState<DisputeResult | null>(null);
  const disputeGeneration = useRef(0);
  const [filingJobId, setFilingJobId] = useState<string | null>(null);
  const [filingReason, setFilingReason] = useState("");
  const filingReasonCodepoints = [...filingReason].length;
  const [filingState, setFilingState] = useState<DisputeFilingState | null>(null);
  const filingController = useRef<AbortController | null>(null);
  const filingAttempt = useRef(0);
  const filingInFlight = useRef<string | null>(null);
  const identityKey = JSON.stringify([user.id, user.role]);
  const identityKeyRef = useRef(identityKey);
  identityKeyRef.current = identityKey;
  requestKeyRef.current = requestKey;
  const jobs = loaded.queryKey === queryKey ? loaded.jobs : [];
  const result = pageResult?.requestKey === requestKey ? pageResult : null;
  const loading = result === null;
  const disputeRequestKey = disputeLookup === null
    ? null
    : JSON.stringify([disputeLookup.ownerId, disputeLookup.jobId, disputeLookup.generation]);
  const disputeRequestKeyRef = useRef(disputeRequestKey);
  disputeRequestKeyRef.current = disputeRequestKey;
  const currentDisputeResult = disputeResult?.requestKey === disputeRequestKey ? disputeResult : null;
  const terminalJobs = jobs.filter((job) => HISTORY_STATUSES.includes(job.status as typeof HISTORY_STATUSES[number]));
  const searchByName = demoJobNamesEnabled();
  const query = search.trim().toLocaleLowerCase("vi");
  const matchingJobs = terminalJobs.filter((job) => {
    if (!query) return true;
    return job.id.toLowerCase().includes(query) || (getJobDisplayTitle(job)?.toLocaleLowerCase("vi").includes(query) ?? false);
  });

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

  useEffect(() => {
    setDisputeLookup(null);
    setDisputeResult(null);
  }, [user.id]);

  useEffect(() => {
    filingController.current?.abort();
    filingController.current = null;
    filingAttempt.current += 1;
    filingInFlight.current = null;
    setFilingJobId(null);
    setFilingReason("");
    setFilingState(null);
  }, [user.id, user.role]);

  useEffect(() => () => filingController.current?.abort(), []);

  useEffect(() => {
    if (disputeLookup === null || disputeLookup.ownerId !== user.id || user.role !== "CLIENT" || disputeLookup.initial !== undefined) return;
    const controller = new AbortController();
    const expectedKey = disputeRequestKey;
    const expectedJobId = disputeLookup.jobId;
    disputesApi.getForJob(expectedJobId, controller.signal)
      .then((dispute) => {
        if (!controller.signal.aborted && disputeRequestKeyRef.current === expectedKey) {
          setDisputeResult({ requestKey: expectedKey!, dispute, error: null });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && disputeRequestKeyRef.current === expectedKey) {
          setDisputeResult({ requestKey: expectedKey!, dispute: null, error });
        }
      });
    return () => controller.abort();
  }, [disputesApi, disputeLookup, disputeRequestKey, user.id, user.role]);

  function showDispute(jobId: string, initial?: DisputeReadResponse) {
    const lookup: DisputeLookup = {
      jobId,
      generation: ++disputeGeneration.current,
      ownerId: user.id,
      ...(initial === undefined ? {} : { initial }),
    };
    const resultKey = JSON.stringify([lookup.ownerId, lookup.jobId, lookup.generation]);
    setDisputeLookup(lookup);
    setDisputeResult(initial === undefined
      ? null
      : { requestKey: resultKey, dispute: initial, error: null });
  }

  function checkDispute(jobId: string) {
    showDispute(jobId);
  }

  function toggleDispute(jobId: string) {
    if (disputeLookup?.ownerId === user.id && disputeLookup.jobId === jobId) {
      setDisputeLookup(null);
      setDisputeResult(null);
      return;
    }
    checkDispute(jobId);
  }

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

  function disputeExpandedFor(jobId: string): boolean {
    return disputeLookup?.ownerId === user.id && disputeLookup.jobId === jobId;
  }

  async function fileDispute(jobId: string) {
    if (user.role !== "CLIENT") return;
    const submissionKey = JSON.stringify([user.id, jobId]);
    if (filingInFlight.current === submissionKey) return;
    const normalizedReason = filingReason.trim();
    if (normalizedReason.length === 0 || [...normalizedReason].length > 1000) {
      setFilingState({
        jobId,
        ownerId: user.id,
        pending: false,
        retryBlocked: false,
        outcomeUnknown: false,
        error: new DisputesApiError("VALIDATION_ERROR", 422),
      });
      return;
    }

    filingController.current?.abort();
    const controller = new AbortController();
    filingController.current = controller;
    const attempt = ++filingAttempt.current;
    filingInFlight.current = submissionKey;
    const expectedIdentity = identityKey;
    setFilingJobId(jobId);
    setFilingState({ jobId, ownerId: user.id, pending: true, retryBlocked: false, outcomeUnknown: false, error: null });
    try {
      const filed = await disputesApi.fileForJob(jobId, normalizedReason, controller.signal);
      if (controller.signal.aborted || identityKeyRef.current !== expectedIdentity || filingAttempt.current !== attempt) return;
      filingController.current = null;
      filingInFlight.current = null;
      setFilingJobId(null);
      setFilingState(null);
      showDispute(jobId, filed);
    } catch (error: unknown) {
      if (controller.signal.aborted || identityKeyRef.current !== expectedIdentity || filingAttempt.current !== attempt) return;
      filingController.current = null;
      filingInFlight.current = null;
      const isDefinitiveClientResponse = error instanceof DisputesApiError && error.status >= 400 && error.status < 500;
      const outcomeUnknown = !isDefinitiveClientResponse;
      const existingDispute = error instanceof DisputesApiError && error.code === "DISPUTE_ALREADY_EXISTS";
      setFilingState({ jobId, ownerId: user.id, pending: false, retryBlocked: outcomeUnknown || existingDispute, outcomeUnknown, error });
      if (
        error instanceof DisputesApiError && error.code === "DISPUTE_ALREADY_EXISTS"
      ) checkDispute(jobId);
      else if (outcomeUnknown) checkDispute(jobId);
    }
  }

  return (
    <div className="job-history">
      <PageIntro
        crumbs={[ROLE_NAMES[user.role], "Lịch sử Job"]}
        icon="history"
        title="Lịch sử Job"
        description="Xem các Job mô phỏng đã kết thúc (hoàn thành, thất bại, đã hủy)."
        actions={<a className="fx-action-link" href="#/jobs">Mở trang Job</a>}
      />
      <Notice>Tìm kiếm chỉ áp dụng trên dữ liệu đã tải. Bộ lọc trạng thái dùng API Jobs.</Notice>

      <Surface className="job-history__panel">
        <div className="job-history__toolbar">
          <label>
            Trạng thái
            <select aria-label="Lọc lịch sử theo trạng thái" value={filter} onChange={(event) => changeFilter(event.target.value as HistoryFilter)}>
              {(Object.keys(statusOptions) as HistoryFilter[]).map((value) => <option key={value} value={value}>{statusOptions[value]}</option>)}
            </select>
          </label>
          <label className="job-history__search">
            {searchByName ? "Tên lượt thuê" : "Mã Job"}
            <span className="job-history__search-field">
              <Icon name="search" />
              <input aria-label={searchByName ? "Tìm tên lượt thuê đã tải" : "Tìm mã Job đã tải"} type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={searchByName ? "Nhập tên lượt thuê" : "Nhập mã Job"} />
            </span>
          </label>
          {exportAction}
        </div>

        {result && result.error !== null && (
          <div role="alert" className="job-history__error">
            <span>{safeError(result.error)}</span>
            <button type="button" onClick={retry}>{result.error instanceof JobsApiError && result.error.code === "INVALID_CURSOR" ? "Bắt đầu lại từ trang đầu" : "Tải lại lịch sử"}</button>
          </div>
        )}
        {loading && <p role="status">Đang tải lịch sử Job…</p>}
        {!loading && result?.error === null && matchingJobs.length === 0 && (
          <EmptyState title={terminalJobs.length === 0
            ? "Chưa có Job hoàn thành, thất bại hoặc đã hủy trong kết quả đã tải."
            : "Không có lượt thuê đã tải nào khớp tìm kiếm."} />
        )}
        {matchingJobs.length > 0 && (
          <ul className="job-history__list" aria-label="Kết quả lịch sử Job">
            {matchingJobs.map((job) => {
              const title = getJobDisplayTitle(job);
              const isDisputeOpen = disputeExpandedFor(job.id);
              const canFileDispute = job.status === "COMPLETED" || (job.status === "FAILED" && job.failure_reason !== "SYSTEM_FAULT");
              const filingForJob = filingState?.ownerId === user.id && filingState.jobId === job.id ? filingState : null;
              const isFilingFormOpen = user.role === "CLIENT" && filingJobId === job.id;
              return (
                <li key={job.id}>
                  <div className="job-history__identity">
                    <a
                      className={title ? "job-history__name" : undefined}
                      href={`#/jobs/${job.id}`}
                      aria-label={title ? `Xem chi tiết: ${title}` : `Xem chi tiết Job ${job.id}`}
                    >{title ?? job.id}</a>
                    {!title && <span>Listing {job.listing_id}</span>}
                  </div>
                  <div className="job-history__meta">
                    <JobStatusBadge status={job.status} />
                    <span>{job.gpu_count} GPU · {job.duration_seconds} giây</span>
                    <time dateTime={job.terminal_at ?? job.submitted_at}>{formatDateTime(job.terminal_at ?? job.submitted_at)}</time>
                  </div>
                  {user.role === "CLIENT" && (
                    <div className="job-history__dispute">
                      <button
                        type="button"
                        aria-expanded={isDisputeOpen}
                        aria-controls={`job-dispute-${job.id}`}
                        onClick={() => toggleDispute(job.id)}
                      >{isDisputeOpen ? "Ẩn trạng thái tranh chấp" : "Xem trạng thái tranh chấp"}</button>
                      {canFileDispute && <button
                        type="button"
                        aria-expanded={isFilingFormOpen}
                        aria-controls={`job-dispute-filing-${job.id}`}
                        onClick={() => {
                          if (isFilingFormOpen) setFilingJobId(null);
                          else {
                            setFilingJobId(job.id);
                            setFilingReason("");
                          }
                        }}
                      >{isFilingFormOpen ? "Ẩn biểu mẫu tranh chấp" : "Mở tranh chấp"}</button>}
                      {isFilingFormOpen && <form
                        id={`job-dispute-filing-${job.id}`}
                        className="job-history__dispute-form"
                        aria-label={title ? `Mở tranh chấp: ${title}` : `Mở tranh chấp cho Job ${job.id}`}
                        onSubmit={(event) => {
                          event.preventDefault();
                          void fileDispute(job.id);
                        }}
                      >
                        <label htmlFor={`job-dispute-reason-${job.id}`}>Lý do tranh chấp</label>
                        <p>Máy chủ kiểm tra kết quả đã chấp nhận và thời hạn trước khi tạo tranh chấp.</p>
                        <textarea
                          id={`job-dispute-reason-${job.id}`}
                          required
                          aria-describedby={`job-dispute-reason-count-${job.id}`}
                          rows={4}
                          value={filingReason}
                          onChange={(event) => setFilingReason(event.target.value)}
                          disabled={filingForJob?.pending === true || filingForJob?.retryBlocked === true}
                        />
                        <p id={`job-dispute-reason-count-${job.id}`}>
                          {filingReasonCodepoints} / 1000 ký tự
                        </p>
                        {filingForJob?.pending && <p role="status">Đang gửi tranh chấp…</p>}
                        {filingForJob?.error !== null && filingForJob?.error !== undefined && <div role="alert">
                          <span>{safeFilingError(filingForJob.error)}</span>
                          {filingForJob.outcomeUnknown && <p>Chưa rõ tranh chấp đã được gửi hay chưa. Hãy xem trạng thái tranh chấp trước khi thử lại.</p>}
                        </div>}
                        {!filingForJob?.retryBlocked && <button type="submit" disabled={filingForJob?.pending === true || filingReason.trim().length === 0 || filingReasonCodepoints > 1000}>
                          Gửi tranh chấp
                        </button>}
                      </form>}
                      <div id={`job-dispute-${job.id}`} className="job-history__dispute-result" hidden={!isDisputeOpen}>
                        {isDisputeOpen && !currentDisputeResult && <p role="status">Đang tải hồ sơ tranh chấp…</p>}
                        {isDisputeOpen && currentDisputeResult?.dispute && (
                          <>
                            <p className="job-history__dispute-heading" role="status">
                              Hồ sơ tranh chấp đã lưu. Trạng thái: {disputeStatusLabels[currentDisputeResult.dispute.status]}.
                            </p>
                            <dl>
                              <div><dt>Trạng thái</dt><dd>{disputeStatusLabels[currentDisputeResult.dispute.status]}</dd></div>
                              <div><dt>Quyết định</dt><dd>{currentDisputeResult.dispute.decision
                                ? disputeDecisionLabels[currentDisputeResult.dispute.decision]
                                : "Chưa có quyết định"}</dd></div>
                              <div><dt>Lý do</dt><dd>{currentDisputeResult.dispute.reason ?? "Không cung cấp"}</dd></div>
                              <div><dt>Lý do quyết định</dt><dd>{currentDisputeResult.dispute.decision_reason ?? "Không cung cấp"}</dd></div>
                              <div><dt>Đã gửi</dt><dd><time dateTime={currentDisputeResult.dispute.filed_at}>{formatDateTime(currentDisputeResult.dispute.filed_at)}</time></dd></div>
                              {currentDisputeResult.dispute.resolved_at !== null && <div>
                                <dt>Giải quyết lúc</dt><dd><time dateTime={currentDisputeResult.dispute.resolved_at}>{formatDateTime(currentDisputeResult.dispute.resolved_at)}</time></dd>
                              </div>}
                            </dl>
                            <button type="button" onClick={() => checkDispute(job.id)}>Tải lại trạng thái tranh chấp</button>
                          </>
                        )}
                        {isDisputeOpen && currentDisputeResult?.error instanceof DisputesApiError && currentDisputeResult.error.code === "DISPUTE_NOT_FOUND" && (
                          <p role="status">Không có hồ sơ tranh chấp nào hiển thị cho Job này.</p>
                        )}
                        {isDisputeOpen && currentDisputeResult?.error instanceof DisputesApiError && currentDisputeResult.error.code === "DISPUTE_NOT_FOUND" && (
                          <button type="button" onClick={() => checkDispute(job.id)}>Tải lại trạng thái tranh chấp</button>
                        )}
                        {isDisputeOpen && currentDisputeResult?.error !== null && currentDisputeResult?.error !== undefined &&
                          !(currentDisputeResult.error instanceof DisputesApiError && currentDisputeResult.error.code === "DISPUTE_NOT_FOUND") && (
                            <div role="alert">
                              <span>{safeDisputeError(currentDisputeResult.error)}</span>
                              <button type="button" onClick={() => checkDispute(job.id)}>Thử lại tra cứu tranh chấp</button>
                            </div>
                          )}
                    </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        <div className="job-history__footer">
          <span>Đã tải {terminalJobs.length} Job đã kết thúc</span>
          <button
            type="button"
            disabled={loading || !result?.nextCursor}
            onClick={() => setCursor(result?.nextCursor ?? undefined)}
          >Tải thêm lịch sử</button>
        </div>
      </Surface>
    </div>
  );
}
