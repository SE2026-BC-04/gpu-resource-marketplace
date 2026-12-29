import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import type { DemoAccountRequest, LocalDemoAccountsApi, DemoAccountRole, LocalApprovalMail } from "../../api/localDemoAccounts";
import { LocalDemoAccountsError } from "../../api/localDemoAccounts";
import { SectionHeading, Surface } from "../design-system/components";

const roleLabels: Record<DemoAccountRole, string> = { CLIENT: "Client", WORKER: "Worker", ADMIN: "Admin" };

export function LocalDemoAccountsPanel({ api }: { api: LocalDemoAccountsApi }) {
  const [requests, setRequests] = useState<DemoAccountRequest[]>([]);
  const [busy, setBusy] = useState(false);
  const [approving, setApproving] = useState<string | null>(null);
  const [mail, setMail] = useState<{ id: string; message: LocalApprovalMail } | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    setBusy(true);
    setError(null);
    try { setRequests(await api.list()); }
    catch (caught) { setError(caught instanceof LocalDemoAccountsError ? caught.message : "Không tải được yêu cầu tài khoản."); }
    finally { setBusy(false); }
  }

  useEffect(() => { void refresh(); }, [api]);

  async function viewMail(requestId: string) {
    setError(null);
    setMail(null);
    try { setMail({ id: requestId, message: await api.approvalMail(requestId) }); }
    catch { setError("Không mở được email trong hộp thư demo."); }
  }

  async function approve(request: DemoAccountRequest) {
    if (approving) return;
    setApproving(request.id);
    setError(null);
    setMessage(null);
    try {
      const approved = await api.approve(request.id);
      setRequests((rows) => rows.map((row) => row.id === approved.id ? approved : row));
      setMessage(`Đã duyệt ${approved.login_name}. Thư đặt mật khẩu đã vào hộp thư demo.`);
      await viewMail(approved.id);
    } catch (caught) {
      setError(caught instanceof LocalDemoAccountsError ? caught.message : "Không duyệt được tài khoản.");
    } finally {
      setApproving(null);
    }
  }
  async function createAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setError(null);
    setMessage(null);
    try {
      const result = await api.create({
        login_name: String(data.get("login_name") ?? ""),
        role: String(data.get("role") ?? "CLIENT") as DemoAccountRole,
        display_name: String(data.get("display_name") ?? ""),
        password: String(data.get("password") ?? ""),
      });
      setMessage(`Đã tạo ${roleLabels[result.role]} ${result.login_name}. Mật khẩu chỉ được dùng lúc tạo.`);
      form.reset();
    } catch (caught) {
      setError(caught instanceof LocalDemoAccountsError ? caught.message : "Không tạo được tài khoản.");
    }
  }

  return (
    <Surface aria-label="Quản lý tài khoản local demo">
      <SectionHeading icon="user" title="Tài khoản demo local" />
      <p>Khi Admin duyệt, Foxism gửi thư đặt mật khẩu vào hộp thư demo local.</p>
      {error && <p className="fx-alert" role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      <button type="button" className="fx-button" disabled={busy} onClick={() => void refresh()}>
        {busy ? "Đang tải…" : "Làm mới yêu cầu"}
      </button>
      <div className="fx-demo-account-list" aria-label="Yêu cầu tài khoản">
        {requests.length === 0 && !busy && <p>Chưa có yêu cầu tài khoản.</p>}
        {requests.map((request) => (
          <article className="fx-demo-account-request" key={request.id}>
            <div><strong>{request.login_name}</strong><span>{roleLabels[request.role]} · {request.display_name}</span><span>{request.email}</span></div>
            <span className={request.status === "CREATED" ? "fx-demo-account-status is-created" : "fx-demo-account-status"}>
              {request.status === "CREATED" ? "Đã duyệt" : "Đang chờ"}
            </span>
            {request.status === "CREATED" ? (
              <button type="button" className="fx-button" onClick={() => void viewMail(request.id)}>Xem email đã gửi</button>
            ) : (
              <button type="button" className="fx-button fx-button--primary" disabled={approving !== null} onClick={() => void approve(request)}>
                {approving === request.id ? "Đang duyệt…" : "Duyệt và gửi email"}
              </button>
            )}
            {mail?.id === request.id && (
              <section className="fx-demo-approval-mail" aria-label="Email trong hộp thư demo">
                <span>Đến {mail.message.recipient}</span>
                <strong>{mail.message.subject}</strong>
                <p>{mail.message.body}</p>
                <a className="fx-button" href={mail.message.activation_url} target="_blank" rel="noopener noreferrer">Đặt mật khẩu</a>
              </section>
            )}
          </article>
        ))}
      </div>
      <form className="fx-demo-account-create" onSubmit={(event) => void createAccount(event)}>
        <h3>Tạo tài khoản trực tiếp</h3>
        <label>Tên đăng nhập<input name="login_name" minLength={3} maxLength={80} autoComplete="off" required /></label>
        <label>Vai trò<select name="role" defaultValue="CLIENT"><option value="CLIENT">Client</option><option value="WORKER">Worker</option><option value="ADMIN">Admin</option></select></label>
        <label>Tên hiển thị<input name="display_name" minLength={1} maxLength={160} required /></label>
        <label>Mật khẩu ban đầu<input name="password" type="password" minLength={12} maxLength={256} autoComplete="new-password" required /></label>
        <button type="submit" className="fx-button fx-button--primary">Tạo tài khoản</button>
      </form>
    </Surface>
  );
}
