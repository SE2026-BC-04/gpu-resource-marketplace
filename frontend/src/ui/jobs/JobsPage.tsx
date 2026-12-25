import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import type { AuthUser } from "../../api/auth";
import {
  createJobSubmissionAttempt,
  jobsScopeForRole,
  JobsApiError,
  JOB_STATUSES,
} from "../../api/jobs";
import type { JobCollectionResponse, JobResponse, JobStatus, JobsApi, SignedResultResponse, SubmitJobRequest } from "../../api/jobs";
import { ListingsApiError } from "../../api/listings";
import type { Listing, ListingsApi } from "../../api/listings";
import { ConfirmDialog, EmptyState, Notice, PageIntro, SectionHeading, StatCard, StatusPill, Surface } from "../design-system/components";
import { formatDateTime } from "../design-system/format";
import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import { jobDetailsHref, ROLE_NAMES } from "../shell/routes";
import { failureLabels, jobStatusLabels } from "./labels";
import "./jobs.css";

const jobErrorMessages: Record<string, string> = {
  IDEMPOTENCY_KEY_REQUIRED: "Yêu cầu thiếu khóa chống gửi trùng.",
  INVALID_JSON: "Dữ liệu yêu cầu không hợp lệ.",
  UNKNOWN_FIELD: "Yêu cầu chứa trường không được hỗ trợ.",
  INVALID_CURSOR: "Trang dữ liệu không còn hợp lệ. Hãy tải lại danh sách.",
  INVALID_FILTER: "Bộ lọc Job không hợp lệ.",
  UNAUTHENTICATED: "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.",
  UNAUTHORIZED: "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.",
  FORBIDDEN: "Bạn không có quyền thực hiện thao tác này.",
  LISTING_NOT_FOUND: "Không tìm thấy GPU Listing.",
  JOB_NOT_FOUND: "Không tìm thấy Job.",
  LISTING_PAUSED: "GPU Listing đang tạm dừng, chưa nhận Job.",
  JOB_NOT_CANCELLABLE: "Chỉ có thể hủy Job đang chờ.",
  SIGNED_RESULT_NOT_FOUND: "Chưa có kết quả đã ký được chấp nhận cho Job này.",
  IDEMPOTENCY_KEY_REUSED: "Khóa yêu cầu này đã được dùng với nội dung khác.",
  VALIDATION_ERROR: "Thông tin Job không hợp lệ.",
  JOB_GPU_EXCEEDS_LISTING_TOTAL: "Số GPU yêu cầu vượt tổng GPU của Listing.",
  DEPENDENCY_UNAVAILABLE: "Dịch vụ tạm thời chưa sẵn sàng.",
  NETWORK_ERROR: "Không kết nối được máy chủ. Kiểm tra mạng và thử lại.",
  INVALID_RESPONSE: "Máy chủ trả về dữ liệu không hợp lệ.",
};

export function safeJobErrorMessage(error: JobsApiError): string {
  const message = Object.prototype.hasOwnProperty.call(jobErrorMessages, error.code)
    ? jobErrorMessages[error.code]
    : undefined;
  return typeof message === "string" ? message : "Không thể xử lý yêu cầu lúc này.";
}

function safeError(error: unknown): { message: string; requestId?: string } {
  if (error instanceof JobsApiError) {
    return { message: safeJobErrorMessage(error), requestId: error.requestId };
  }
  return { message: "Không thể xử lý yêu cầu lúc này." };
}

function ErrorNotice({ error, retry, retryLabel = "Thử lại" }: { error: unknown; retry?: () => void; retryLabel?: string }) {
  const detail = safeError(error);
  return (
    <div className="jobs-error" role="alert">
      <span>{detail.message}</span>
      {detail.requestId && <small>Mã yêu cầu: <code>{detail.requestId}</code></small>}
      {retry && <button type="button" className="fx-button" onClick={retry}>{retryLabel}</button>}
    </div>
  );
}

const statusIcons: Record<JobStatus, IconName> = { QUEUED: "clock", RUNNING: "play", COMPLETED: "check", FAILED: "close", CANCELLED: "ban" };

export function JobStatusBadge({ status }: { status: JobStatus }) {
  return <span className={`job-status job-status--${status.toLowerCase()}`} role="status"><Icon name={statusIcons[status]} />{jobStatusLabels[status]}</span>;
}

function SignedResultPanel({ jobId, api }: { jobId: string; api: JobsApi }) {
  const [receipt, setReceipt] = useState<SignedResultResponse | null>(null);
  const [error, setError] = useState<unknown | null>(null);
  const [loading, setLoading] = useState(false);
  const activeRequest = useRef<AbortController | null>(null);

  useEffect(() => () => {
    activeRequest.current?.abort();
    activeRequest.current = null;
  }, []);

  async function load() {
    if (activeRequest.current) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setLoading(true);
    setError(null);
    try {
      const result = await api.getSignedResult(jobId, controller.signal);
      if (!controller.signal.aborted) setReceipt(result);
    } catch (caught) {
      if (!controller.signal.aborted) setError(caught);
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setLoading(false);
      }
    }
  }

  const missing = error instanceof JobsApiError && error.code === "SIGNED_RESULT_NOT_FOUND";
  return (
    <section className="signed-result" aria-labelledby="signed-result-title">
      <h4 id="signed-result-title">Kết quả đã ký</h4>
      {!receipt && <button type="button" className="fx-button" disabled={loading} onClick={() => void load()}>
        {loading ? "Đang tải kết quả…" : missing ? "Tải lại kết quả đã ký" : "Xem kết quả đã ký"}
      </button>}
      {loading && <p role="status">Đang tải biên nhận Signed Result V1…</p>}
      {missing && <p role="status">Chưa có kết quả đã ký được chấp nhận cho Job này.</p>}
      {error !== null && !missing && <ErrorNotice error={error} />}
      {receipt && <>
        <p role="status">API xác nhận biên nhận Signed Result V1 này đã được chấp nhận.</p>
        <p className="signed-result-note">Manager đã chấp nhận biên nhận này; đây không phải sự thật gốc của mô phỏng.</p>
        <dl>
          <dt>Kết quả</dt><dd>{receipt.payload.outcome}</dd>
          {receipt.payload.failure_reason && <><dt>Nguyên nhân lỗi</dt><dd>{failureLabels[receipt.payload.failure_reason]}</dd></>}
          <dt>Mã kết quả</dt><dd><code>{receipt.payload.result_id}</code></dd>
          <dt>Mã lần chạy</dt><dd><code>{receipt.payload.attempt_id}</code></dd>
          <dt>Mã Worker</dt><dd><code>{receipt.payload.worker_id}</code></dd>
          <dt>Mã Listing</dt><dd><code>{receipt.payload.listing_id}</code></dd>
          <dt>Mã khóa</dt><dd><code>{receipt.payload.key_id}</code></dd>
          <dt>SHA-256</dt><dd><code>{receipt.payload.result_digest}</code></dd>
          <dt>Hoàn tất lúc</dt><dd><time dateTime={receipt.payload.finished_at}>{receipt.payload.finished_at}</time></dd>
          <dt>Chấp nhận lúc</dt><dd><time dateTime={receipt.accepted_at}>{receipt.accepted_at}</time></dd>
          <dt>Chữ ký</dt><dd><code>{receipt.signature}</code></dd>
        </dl>
      </>}
    </section>
  );
}

export function JobsList({
  jobs,
  loading,
  selectedId,
  onSelect,
}: {
  jobs: JobResponse[];
  loading: boolean;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (loading) return <p role="status">Đang tải Job…</p>;
  if (jobs.length === 0) return <EmptyState title="Không có Job nào ở trang này." />;
  return (
    <>
      <div className="jobs-list-head" aria-hidden="true"><span>Mã Job</span><span>Trạng thái</span><span>Tài nguyên</span><span>Tạo lúc</span></div>
      <ul className="jobs-list" aria-label="Danh sách Job">
        {jobs.map((job) => (
          <li key={job.id}>
            <button
              type="button"
              className="jobs-list-item"
              aria-current={selectedId === job.id ? "true" : undefined}
              onClick={() => onSelect(job.id)}
            >
              <span><code>{job.id}</code><small>Listing {job.listing_id}</small></span>
              <JobStatusBadge status={job.status} />
              <small>{job.gpu_count} GPU · {job.duration_seconds} giây</small>
              <small>{formatDateTime(job.submitted_at)}</small>
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}

type DetailRequestContext = {
  jobId: string;
  requestKey: string;
  generation: number;
};

type CancelActionLifecycle = {
  busy: boolean;
  error: unknown | null;
  inFlight: boolean;
  needsReconciliation: boolean;
};

function newCancelActionLifecycle(): CancelActionLifecycle {
  return { busy: false, error: null, inFlight: false, needsReconciliation: false };
}

export function CancelJobAction({ job, api, requestContext, lifecycle, onLifecycleChange, onCancelled, onReconciled, onReconcileStart, onConflict }: {
  job: JobResponse;
  api: JobsApi;
  requestContext: DetailRequestContext;
  lifecycle: CancelActionLifecycle;
  onLifecycleChange: () => void;
  onCancelled: (job: JobResponse, context: DetailRequestContext) => void;
  onReconciled: (job: JobResponse, context: DetailRequestContext) => void;
  onReconcileStart: (context: DetailRequestContext) => DetailRequestContext;
  onConflict: () => void;
}) {
  const [confirming, setConfirming] = useState(false);

  function updateLifecycle(patch: Partial<CancelActionLifecycle>) {
    Object.assign(lifecycle, patch);
    onLifecycleChange();
  }

  async function reconcile() {
    if (lifecycle.inFlight) return;
    updateLifecycle({ inFlight: true, busy: true, error: null });
    const reconciliationContext = onReconcileStart(requestContext);
    try {
      const reconciledJob = await api.getJob(job.id);
      onReconciled(reconciledJob, reconciliationContext);
      updateLifecycle({ needsReconciliation: false });
    } catch (caught) {
      updateLifecycle({ needsReconciliation: true, error: caught });
    } finally {
      updateLifecycle({ inFlight: false, busy: false });
    }
  }

  if (job.status !== "QUEUED") return null;

  async function cancel() {
    if (lifecycle.inFlight || lifecycle.needsReconciliation) return;
    updateLifecycle({ inFlight: true, busy: true, error: null });
    try {
      const cancelledJob = await api.cancelJob(job.id);
      onCancelled(cancelledJob, requestContext);
      updateLifecycle({ error: null });
    } catch (caught) {
      if (caught instanceof JobsApiError && ((caught.status === 409 && caught.code === "JOB_NOT_CANCELLABLE") || caught.status === 0 || caught.status >= 500)) {
        updateLifecycle({ needsReconciliation: true });
        onConflict();
        updateLifecycle({ inFlight: false, busy: false });
        await reconcile();
      } else {
        updateLifecycle({ error: caught });
      }
    } finally {
      updateLifecycle({ inFlight: false, busy: false });
    }
  }

  return (
    <div className="jobs-action">
      {lifecycle.error !== null && <ErrorNotice error={lifecycle.error} retry={lifecycle.needsReconciliation ? reconcile : undefined} retryLabel="Tải lại trạng thái" />}
      <button type="button" className="fx-button jobs-danger" disabled={lifecycle.busy || lifecycle.needsReconciliation} onClick={() => setConfirming(true)}>
        {lifecycle.busy ? "Đang hủy…" : "Hủy Job"}
      </button>
      {confirming && <ConfirmDialog
        title="Hủy Job đang chờ?"
        confirmLabel="Xác nhận hủy"
        onClose={() => setConfirming(false)}
        onConfirm={() => { setConfirming(false); void cancel(); }}
      >
        <p>Chỉ có thể hủy khi Job còn ở trạng thái chờ.</p>
        <p>Job chỉ được coi là đã hủy khi API phản hồi thành công.</p>
      </ConfirmDialog>}
    </div>
  );
}

function JobProgress({ job }: { job: JobResponse }) {
  const failed = job.status === "FAILED";
  const steps = [
    { title: "Đã gửi yêu cầu", at: job.submitted_at, waiting: "" },
    { title: "Phân bổ và mô phỏng", at: job.started_at, waiting: job.terminal_at ? "Chưa bắt đầu" : "Chờ phân bổ" },
    { title: "Kết thúc", at: job.terminal_at, waiting: "Chưa có kết quả" },
  ];
  return (
    <ol className="job-progress" aria-label="Tiến trình Job">
      {steps.map(({ title, at, waiting }, index) => (
        <li key={title} className={at === null ? undefined : index === 2 && failed ? "is-failed" : "is-done"}>
          <span className="job-progress-mark">{at !== null && <Icon name={index === 2 && failed ? "close" : "check"} />}</span>
          <strong>{title}</strong>
          {at === null ? <small>{waiting}</small> : <time dateTime={at}>{formatDateTime(at)}</time>}
        </li>
      ))}
    </ol>
  );
}

export function JobDetail({ job, role, api, requestContext, cancelLifecycle, onCancelLifecycleChange, onCancelled, onReconciled, onReconcileStart, onConflict }: {
  job: JobResponse;
  role: AuthUser["role"];
  api: JobsApi;
  requestContext: DetailRequestContext;
  cancelLifecycle: CancelActionLifecycle;
  onCancelLifecycleChange: () => void;
  onCancelled: (job: JobResponse, context: DetailRequestContext) => void;
  onReconciled: (job: JobResponse, context: DetailRequestContext) => void;
  onReconcileStart: (context: DetailRequestContext) => DetailRequestContext;
  onConflict: () => void;
}) {
  return (
    <section className="job-detail" aria-label="Chi tiết Job">
      <div className="job-detail-heading">
        <h2>Chi tiết Job</h2><JobStatusBadge status={job.status} />
        {role === "CLIENT" && <CancelJobAction
          key={job.id}
          job={job}
          api={api}
          requestContext={requestContext}
          lifecycle={cancelLifecycle}
          onLifecycleChange={onCancelLifecycleChange}
          onCancelled={onCancelled}
          onReconciled={onReconciled}
          onReconcileStart={onReconcileStart}
          onConflict={onConflict}
        />}
      </div>
      {job.status === "COMPLETED" && <Notice tone="brand" title="Kết quả mô phỏng đã được backend xác nhận.">Đây không phải bằng chứng đã chạy mã trên GPU thật.</Notice>}
      {job.status === "FAILED" && <Notice tone="error" title="Job mô phỏng kết thúc với lỗi">{job.failure_reason === "SYSTEM_FAULT"
        ? "Hệ thống chưa nhận được kết quả hợp lệ; lỗi này không tính cho Worker."
        : "Xem nguyên nhân trong thông tin Job bên dưới."}</Notice>}
      <JobProgress job={job} />
      <div className="job-detail-columns">
        <div className="job-detail-info">
          <h3>Thông tin Job</h3>
          <dl>
            <dt>Mã Job</dt><dd><code>{job.id}</code></dd>
            <dt>Mã Listing</dt><dd><code>{job.listing_id}</code></dd>
            {role === "CLIENT" && job.worker_id && <><dt>Mã Worker</dt><dd><code>{job.worker_id}</code></dd></>}
            <dt>Số GPU</dt><dd>{job.gpu_count}</dd>
            <dt>Thời lượng</dt><dd>{job.duration_seconds} giây</dd>
            {job.status === "FAILED" && job.failure_reason && <><dt>Nguyên nhân lỗi</dt><dd>{failureLabels[job.failure_reason]}</dd></>}
          </dl>
        </div>
        <div className="job-detail-side">
          {role === "CLIENT" && (job.status === "COMPLETED" || (job.status === "FAILED" && (job.failure_reason === "WORKER_FAULT" || job.failure_reason === "JOB_FAULT"))) &&
            <SignedResultPanel jobId={job.id} api={api} />}
          <div className="job-detail-info">
            <h3>Thanh toán và quyết toán</h3>
            <StatusPill>Chưa có dữ liệu</StatusPill>
            <p>API chưa cung cấp thông tin thanh toán cho Job.</p>
          </div>
          {role === "WORKER" && <Notice tone="brand">Worker không tự xác nhận hoàn thành hoặc quyết toán; backend quyết định.</Notice>}
        </div>
      </div>
    </section>
  );
}

function uncertainSubmit(error: unknown): boolean {
  return error instanceof JobsApiError && (error.status === 0 || error.status >= 500);
}

export function SubmitJobForm({ onSubmit, onSubmitted, listingsApi }: {
  onSubmit: (attempt: ReturnType<typeof createJobSubmissionAttempt>) => Promise<JobResponse>;
  onSubmitted: (job: JobResponse) => void;
  listingsApi?: ListingsApi;
}) {
  const [listingId, setListingId] = useState("");
  const [availableListings, setAvailableListings] = useState<Listing[]>([]);
  const [listingCursor, setListingCursor] = useState<string | null>(null);
  const [listingLoadError, setListingLoadError] = useState(false);
  const [listingCursorInvalid, setListingCursorInvalid] = useState(false);
  const [listingsLoading, setListingsLoading] = useState(false);
  const [gpuCount, setGpuCount] = useState("1");
  const [duration, setDuration] = useState("60");
  const [busy, setBusy] = useState(false);
  const [lastAttempt, setLastAttempt] = useState<ReturnType<typeof createJobSubmissionAttempt> | null>(null);
  const [uncertainAttempt, setUncertainAttempt] = useState<ReturnType<typeof createJobSubmissionAttempt> | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const inFlight = useRef(false);
  const listingRequest = useRef<AbortController | null>(null);
  const listingGeneration = useRef(0);
  const listingLoadingRef = useRef(false);

  const loadListingPage = useCallback(async (cursor: string | undefined, append: boolean) => {
    if (!listingsApi || listingLoadingRef.current) return;
    const controller = new AbortController();
    const generation = ++listingGeneration.current;
    listingRequest.current = controller;
    listingLoadingRef.current = true;
    setListingsLoading(true);
    setListingLoadError(false);
    try {
      const page = await listingsApi.list(
        { scope: "marketplace", status: "ACTIVE", limit: 20, cursor },
        controller.signal,
      );
      if (controller.signal.aborted || generation !== listingGeneration.current) return;
      const eligible = page.items.filter((listing) =>
        listing.status === "ACTIVE" && listing.accepting_jobs,
      );
      setAvailableListings((current) => {
        if (!append) return eligible;
        const byId = new Map(current.map((listing) => [listing.id, listing]));
        for (const listing of eligible) byId.set(listing.id, listing);
        return [...byId.values()];
      });
      setListingCursor(page.next_cursor);
      setListingCursorInvalid(false);
    } catch (error) {
      if (!controller.signal.aborted && generation === listingGeneration.current) {
        setListingCursorInvalid(error instanceof ListingsApiError && error.code === "INVALID_CURSOR");
        setListingLoadError(true);
      }
    } finally {
      if (listingRequest.current === controller) {
        listingRequest.current = null;
        listingLoadingRef.current = false;
        setListingsLoading(false);
      }
    }
  }, [listingsApi]);

  useEffect(() => {
    if (!listingsApi) return;
    void loadListingPage(undefined, false);
    return () => {
      listingGeneration.current += 1;
      listingRequest.current?.abort();
      listingRequest.current = null;
      listingLoadingRef.current = false;
    };
  }, [listingsApi, loadListingPage]);

  async function sendAttempt(attempt: ReturnType<typeof createJobSubmissionAttempt>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setSuccess(null);
    try {
      const job = await onSubmit(attempt);
      setLastAttempt(null);
      setUncertainAttempt(null);
      setSuccess(`Đã gửi Job ${job.id}. Trạng thái hiện tại: ${jobStatusLabels[job.status]}.`);
      onSubmitted(job);
    } catch (caught) {
      setError(caught);
      setLastAttempt(attempt);
      setUncertainAttempt(uncertainSubmit(caught) ? attempt : null);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current || uncertainAttempt) return;
    setError(null);
    if (listingsApi && !availableListings.some((listing) => listing.id === listingId)) {
      setError(new JobsApiError("VALIDATION_ERROR", 422));
      return;
    }
    try {
      const request: SubmitJobRequest = {
        listing_id: listingId,
        gpu_count: Number(gpuCount),
        duration_seconds: Number(duration),
      };
      const prior = lastAttempt;
      const attempt = prior &&
        prior.request.listing_id === request.listing_id &&
        prior.request.gpu_count === request.gpu_count &&
        prior.request.duration_seconds === request.duration_seconds
        ? prior
        : createJobSubmissionAttempt(request);
      void sendAttempt(attempt);
    } catch {
      setError(new JobsApiError("VALIDATION_ERROR", 422));
    }
  }

  return (
    <Surface className="submit-job" aria-labelledby="submit-job-title">
      <SectionHeading icon="chip" title="Gửi Job mô phỏng" id="submit-job-title" />
      <p>API kiểm tra lại trạng thái Listing, quyền và số GPU còn trống khi nhận yêu cầu.</p>
      <form onSubmit={submit} noValidate>
        {listingsApi ? <>
          <label>Listing đang nhận Job
            <select
              value={listingId}
              onChange={(event) => setListingId(event.target.value)}
              disabled={busy || !!uncertainAttempt || listingsLoading || availableListings.length === 0}
              required
            >
              <option value="">Chọn một Listing</option>
              {availableListings.map((listing) => <option key={listing.id} value={listing.id}>
                {listing.worker.display_name} · {listing.gpu_model} · {listing.vram_gb} GB · {listing.available_gpu_count} GPU trống
              </option>)}
            </select>
          </label>
          <p className="fx-hint">Listing và số GPU trống là ảnh chụp tại thời điểm tải, chưa phải đặt chỗ. Máy chủ kiểm tra lại trước khi tạo Job.</p>
          {listingsLoading && <p role="status">Đang tải Listing…</p>}
          {listingLoadError && <div className="jobs-error" role="alert">
            <span>Không tải được Listing.</span>
            <button type="button" className="fx-button" disabled={listingsLoading} onClick={() => void (listingCursorInvalid
              ? loadListingPage(undefined, false)
              : loadListingPage(listingCursor ?? undefined, availableListings.length > 0))}>
              {listingCursorInvalid ? "Bắt đầu lại từ trang đầu" : availableListings.length > 0 ? "Thử tải thêm Listing" : "Thử tải lại Listing"}
            </button>
          </div>}
          {!listingsLoading && !listingLoadError && availableListings.length === 0 && listingCursor === null &&
            <p role="status">Hiện không có Listing nào nhận Job.</p>}
          {listingCursor !== null && <button
            type="button"
            className="fx-button"
            disabled={listingsLoading || !!uncertainAttempt}
            onClick={() => void loadListingPage(listingCursor, true)}
          >{listingsLoading ? "Đang tải Listing…" : "Tải thêm Listing"}</button>}
        </> : <label>Mã Listing (UUIDv4)
          <input value={listingId} onChange={(event) => setListingId(event.target.value)} disabled={busy || !!uncertainAttempt} required />
        </label>}
        <div className="submit-job-numbers">
          <label>Số lượng GPU
            <input type="number" min="1" max="2147483647" step="1" value={gpuCount} onChange={(event) => setGpuCount(event.target.value)} disabled={busy || !!uncertainAttempt} required />
          </label>
          <label>Thời lượng (giây)
            <input type="number" min="1" max="2147483647" step="1" value={duration} onChange={(event) => setDuration(event.target.value)} disabled={busy || !!uncertainAttempt} required />
          </label>
        </div>
        <button type="submit" className="fx-button fx-button--primary" disabled={busy || !!uncertainAttempt || (!!listingsApi && !availableListings.some((listing) => listing.id === listingId))}>
          {busy ? "Đang gửi…" : "Gửi Job"}
        </button>
      </form>
      {error !== null && <ErrorNotice error={error} />}
      {success && <p className="jobs-success" role="status">{success}</p>}
      {uncertainAttempt && (
        <div className="jobs-uncertain" role="group" aria-label="Gửi lại đúng yêu cầu cũ">
          <p>Chưa rõ máy chủ đã ghi nhận yêu cầu này hay chưa. Giữ trang này mở và gửi lại cùng nội dung, cùng khóa để tránh tạo trùng Job.</p>
          <button type="button" className="fx-button" disabled={busy} onClick={() => void sendAttempt(uncertainAttempt)}>
            {busy ? "Đang gửi lại…" : "Gửi lại yêu cầu cũ"}
          </button>
        </div>
      )}
    </Surface>
  );
}

const pageTitles: Record<AuthUser["role"], string> = { CLIENT: "Job của tôi", WORKER: "Job được giao", ADMIN: "Tất cả Job" };
const pageScopes: Record<AuthUser["role"], string> = {
  CLIENT: "Quản lý các Job mô phỏng bạn đã gửi.",
  WORKER: "Chỉ hiển thị Job thuộc Worker hiện tại.",
  ADMIN: "Chỉ xem; Admin không có quyền hủy hoặc sửa Job.",
};

export function JobsPage({ api, user, allowSubmit = true, selectedJobId, listingsApi }: {
  api: JobsApi;
  user: AuthUser;
  allowSubmit?: boolean;
  selectedJobId?: string | null;
  listingsApi?: ListingsApi;
}) {
  const emptyCollection: JobCollectionResponse = { items: [], next_cursor: null };
  const [listResult, setListResult] = useState<{
    key: string;
    collection: JobCollectionResponse;
    error: unknown | null;
  } | null>(null);
  const [statusFilter, setStatusFilter] = useState<JobStatus | "">("");
  const [cursor, setCursor] = useState<string | undefined>();
  const [previousCursors, setPreviousCursors] = useState<Array<string | undefined>>([]);
  const [selectedId, setSelectedId] = useState<string | null>(selectedJobId ?? null);
  const [detailResult, setDetailResult] = useState<{
    key: string;
    job: JobResponse | null;
    error: unknown | null;
  } | null>(null);
  const [reloadVersion, setReloadVersion] = useState(0);
  const [detailReloadVersion, setDetailReloadVersion] = useState(0);
  const [detailGeneration, setDetailGeneration] = useState(0);
  const listRequestKey = JSON.stringify([user.id, user.role, statusFilter, cursor ?? null, reloadVersion]);
  const detailRequestKey = JSON.stringify([user.id, user.role, selectedId, detailReloadVersion]);
  const detailRequestKeyRef = useRef(detailRequestKey);
  const selectedIdRef = useRef(selectedId);
  const detailGenerationRef = useRef(0);
  const cancelLifecyclesRef = useRef(new Map<string, CancelActionLifecycle>());
  const [, refreshCancelLifecycles] = useState(0);
  const detailPanel = useRef<HTMLElement | null>(null);
  // The detail sits below the list: bring it into view when it was opened on purpose, not after a submit.
  const revealDetail = useRef(selectedJobId != null);
  detailRequestKeyRef.current = detailRequestKey;
  selectedIdRef.current = selectedId;
  const collection = listResult?.key === listRequestKey ? listResult.collection : emptyCollection;
  const listError = listResult?.key === listRequestKey ? listResult.error : null;
  const listLoading = listResult?.key !== listRequestKey;
  const detail = detailResult?.key === detailRequestKey ? detailResult.job : null;
  const detailError = detailResult?.key === detailRequestKey ? detailResult.error : null;
  const detailLoading = selectedId !== null && detailResult?.key !== detailRequestKey;

  useEffect(() => {
    const controller = new AbortController();
    api.listJobs({ scope: jobsScopeForRole(user.role), limit: 20, cursor, ...(statusFilter ? { status: statusFilter } : {}) }, controller.signal)
      .then((collection) => { if (!controller.signal.aborted) setListResult({ key: listRequestKey, collection, error: null }); })
      .catch((error: unknown) => { if (!controller.signal.aborted) setListResult({ key: listRequestKey, collection: emptyCollection, error }); });
    return () => controller.abort();
  }, [api, user.id, user.role, cursor, statusFilter, reloadVersion]);

  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    const requestKey = detailRequestKey;
    const requestGeneration = ++detailGenerationRef.current;
    setDetailGeneration(requestGeneration);
    api.getJob(selectedId, controller.signal)
      .then((job) => {
        if (
          !controller.signal.aborted &&
          job.id === selectedId &&
          selectedIdRef.current === selectedId &&
          detailRequestKeyRef.current === requestKey &&
          detailGenerationRef.current === requestGeneration
        ) setDetailResult({ key: requestKey, job, error: null });
      })
      .catch((error: unknown) => {
        if (
          !controller.signal.aborted &&
          selectedIdRef.current === selectedId &&
          detailRequestKeyRef.current === requestKey &&
          detailGenerationRef.current === requestGeneration
        ) setDetailResult({ key: requestKey, job: null, error });
      });
    return () => controller.abort();
  }, [api, user.id, user.role, selectedId, detailReloadVersion]);

  useEffect(() => {
    if (detail === null || !revealDetail.current) return;
    revealDetail.current = false;
    detailPanel.current?.scrollIntoView?.({ block: "start" });
  }, [detail]);

  function changeFilter(value: JobStatus | "") {
    setStatusFilter(value);
    setCursor(undefined);
    setPreviousCursors([]);
  }

  function nextPage() {
    if (!collection.next_cursor) return;
    setPreviousCursors((previous) => [...previous, cursor]);
    setCursor(collection.next_cursor);
  }

  function previousPage() {
    if (previousCursors.length === 0) return;
    setCursor(previousCursors[previousCursors.length - 1]);
    setPreviousCursors((previous) => previous.slice(0, -1));
  }

  function submitSucceeded(job: JobResponse) {
    const nextDetailReloadVersion = detailReloadVersion + 1;
    const nextKey = JSON.stringify([user.id, user.role, job.id, nextDetailReloadVersion]);
    detailGenerationRef.current += 1;
    setDetailGeneration(detailGenerationRef.current);
    detailRequestKeyRef.current = nextKey;
    selectedIdRef.current = job.id;
    setSelectedId(job.id);
    setDetailResult({ key: nextKey, job, error: null });
    setDetailReloadVersion(nextDetailReloadVersion);
    setReloadVersion((version) => version + 1);
  }

  function isCurrentDetailRequest(context: DetailRequestContext): boolean {
    return context.jobId === selectedIdRef.current &&
      context.requestKey === detailRequestKeyRef.current &&
      context.generation === detailGenerationRef.current;
  }

  function cancelled(job: JobResponse, context: DetailRequestContext) {
    if (job.id === context.jobId && isCurrentDetailRequest(context)) {
      setDetailResult({ key: context.requestKey, job, error: null });
    }
    setReloadVersion((version) => version + 1);
  }

  function reconciled(job: JobResponse, context: DetailRequestContext) {
    if (job.id === context.jobId && isCurrentDetailRequest(context)) {
      setDetailResult({ key: context.requestKey, job, error: null });
    }
  }

  function beginReconciliation(context: DetailRequestContext): DetailRequestContext {
    if (!isCurrentDetailRequest(context)) return context;
    const generation = ++detailGenerationRef.current;
    setDetailGeneration(generation);
    return { ...context, generation };
  }

  function cancelLifecycleFor(jobId: string): CancelActionLifecycle {
    let lifecycle = cancelLifecyclesRef.current.get(jobId);
    if (!lifecycle) {
      lifecycle = newCancelActionLifecycle();
      cancelLifecyclesRef.current.set(jobId, lifecycle);
    }
    return lifecycle;
  }

  function reloadSelectedDetail() {
    const nextVersion = detailReloadVersion + 1;
    const nextKey = JSON.stringify([user.id, user.role, selectedId, nextVersion]);
    detailGenerationRef.current += 1;
    setDetailGeneration(detailGenerationRef.current);
    detailRequestKeyRef.current = nextKey;
    setDetailReloadVersion(nextVersion);
  }

  function selectJob(id: string) {
    const nextKey = JSON.stringify([user.id, user.role, id, detailReloadVersion]);
    detailGenerationRef.current += 1;
    setDetailGeneration(detailGenerationRef.current);
    detailRequestKeyRef.current = nextKey;
    selectedIdRef.current = id;
    revealDetail.current = true;
    setSelectedId(id);
    if (selectedJobId !== undefined && window.location.hash.startsWith("#/jobs")) {
      window.location.hash = jobDetailsHref(id);
    }
  }

  useEffect(() => {
    if (selectedJobId === undefined || selectedJobId === selectedIdRef.current) return;
    if (selectedJobId === null) {
      detailGenerationRef.current += 1;
      setDetailGeneration(detailGenerationRef.current);
      selectedIdRef.current = null;
      setSelectedId(null);
      setDetailResult(null);
      return;
    }
    selectJob(selectedJobId);
  }, [selectedJobId]);

  return (
    <section className="jobs-page" aria-labelledby="jobs-page-title">
      <PageIntro crumbs={[ROLE_NAMES[user.role], pageTitles[user.role]]} title={pageTitles[user.role]} titleId="jobs-page-title" description={pageScopes[user.role]} />
      {!listLoading && listError === null && collection.items.length > 0 && <div className="fx-stats" role="group" aria-label="Số Job trên trang này">
        <StatCard icon="briefcase" label="Job trên trang này" value={collection.items.length} />
        <StatCard icon="play" tone="info" label={jobStatusLabels.RUNNING} value={collection.items.filter((job) => job.status === "RUNNING").length} />
        <StatCard icon="clock" tone="pending" label={jobStatusLabels.QUEUED} value={collection.items.filter((job) => job.status === "QUEUED").length} />
        <StatCard icon="check" tone="success" label={jobStatusLabels.COMPLETED} value={collection.items.filter((job) => job.status === "COMPLETED").length} />
        <StatCard icon="close" tone="error" label={jobStatusLabels.FAILED} value={collection.items.filter((job) => job.status === "FAILED").length} />
      </div>}
      {user.role === "CLIENT" && allowSubmit && <SubmitJobForm key={user.id} listingsApi={listingsApi} onSubmit={(attempt) => api.submitJob(attempt)} onSubmitted={submitSucceeded} />}
      {user.role === "CLIENT" && !allowSubmit && <p className="fx-hint">Chưa thể gửi Job cho tới khi các điều kiện gửi hoàn tất.</p>}
      <Surface className="jobs-browser" aria-labelledby="jobs-list-title">
        <SectionHeading icon="briefcase" title="Danh sách Job" id="jobs-list-title">
          <label>Lọc theo trạng thái
            <select value={statusFilter} onChange={(event) => changeFilter(event.target.value as JobStatus | "")}>
              <option value="">Tất cả trạng thái</option>
              {JOB_STATUSES.map((status) => <option key={status} value={status}>{jobStatusLabels[status]}</option>)}
            </select>
          </label>
        </SectionHeading>
        {listError !== null && <ErrorNotice
          error={listError}
          retry={() => {
            if (listError instanceof JobsApiError && listError.code === "INVALID_CURSOR") {
              setCursor(undefined);
              setPreviousCursors([]);
            }
            setReloadVersion((version) => version + 1);
          }}
          retryLabel={listError instanceof JobsApiError && listError.code === "INVALID_CURSOR" ? "Bắt đầu lại từ trang đầu" : undefined}
        />}
        <JobsList jobs={collection.items} loading={listLoading} selectedId={selectedId} onSelect={selectJob} />
        <nav className="jobs-pagination" aria-label="Phân trang Job">
          <button type="button" className="fx-button" onClick={previousPage} disabled={listLoading || previousCursors.length === 0}>Trang trước</button>
          <button type="button" className="fx-button" onClick={nextPage} disabled={listLoading || !collection.next_cursor}>Trang sau</button>
        </nav>
      </Surface>
      <section className="jobs-detail-panel" aria-live="polite" ref={detailPanel}>
        {detailLoading && <p role="status">Đang tải chi tiết Job…</p>}
        {detailError !== null && <ErrorNotice error={detailError} retry={reloadSelectedDetail} />}
        {detail && <JobDetail
          key={detail.id}
          job={detail}
          role={user.role}
          api={api}
          requestContext={{ jobId: detail.id, requestKey: detailRequestKey, generation: detailGeneration }}
          cancelLifecycle={cancelLifecycleFor(detail.id)}
          onCancelLifecycleChange={() => refreshCancelLifecycles((version) => version + 1)}
          onCancelled={cancelled}
          onReconciled={reconciled}
          onReconcileStart={beginReconciliation}
          onConflict={() => setReloadVersion((version) => version + 1)}
        />}
      </section>
    </section>
  );
}
