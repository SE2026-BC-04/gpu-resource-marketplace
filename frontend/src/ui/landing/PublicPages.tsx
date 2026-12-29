import type { SessionStore, SignedOutReason } from "../../api/session";
import { requestLocalDemoAccount, LocalDemoAccountsError } from "../../api/localDemoAccounts";
import { useState } from "react";
import type { FormEvent } from "react";
import { config } from "../../config";
import { LoginForm } from "../auth/LoginForm";
import { Breadcrumbs, Notice, Surface } from "../design-system/components";
import { FoxMark, Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import { ExplorerPage } from "../explorer/ExplorerState";
import { PublicShell } from "../shell/PublicShell";
import type { PublicView } from "../shell/routes";
import { LocalAccountActivation } from "./LocalAccountActivation";
import "./landing.css";

const steps: { icon: IconName; title: string; text: string }[] = [
  { icon: "search", title: "1. Khám phá", text: "Tìm và so sánh các GPU phù hợp: cấu hình, số GPU còn trống, trạng thái và uy tín nhà cung cấp." },
  { icon: "layers", title: "2. Đặt thuê GPU", text: "Chọn Listing, số GPU và thời lượng. Hệ thống kiểm tra lại điều kiện khi nhận yêu cầu." },
  { icon: "chart", title: "3. Theo dõi kết quả", text: "Theo dõi trạng thái Job, xem biên nhận kết quả đã ký và quản lý lịch sử." },
];

function LandingPage() {
  return (
    <div className="fx-landing">
      <section className="fx-hero" aria-labelledby="welcome-title">
        <Breadcrumbs items={["Trang chủ"]} />
        <h1 id="welcome-title">Khám phá tài nguyên GPU <span>cho Job mô phỏng</span></h1>
        <p>Nền tảng kết nối nhu cầu sử dụng GPU và nguồn GPU nhàn rỗi, phục vụ các Job mô phỏng.</p>
        <div className="fx-hero-actions">
          <a className="fx-action-link fx-action-link--primary" href="#/listings"><Icon name="search" />Tìm GPU</a>
          <a className="fx-action-link fx-action-link--outline" href="#/listings?scope=mine"><Icon name="upload" />Cung cấp GPU</a>
        </div>
        <p className="fx-hint"><Icon name="lock" /> Đăng nhập để thuê hoặc cung cấp GPU.</p>
      </section>
      <Notice tone="brand" title="Bản thử nghiệm">Không chạy mã tùy ý trên GPU thật; thanh toán phụ thuộc tích hợp.</Notice>
      <section aria-labelledby="how-title">
        <h2 id="how-title">Cách hoạt động</h2>
        <ol className="fx-steps">
          {steps.map((step) => (
            <li key={step.title}>
              <span className="fx-stat-icon fx-stat-icon--brand"><Icon name={step.icon} /></span>
              <div><h3>{step.title}</h3><p>{step.text}</p></div>
            </li>
          ))}
        </ol>
      </section>
      <Surface className="fx-limits" aria-labelledby="limits-title">
        <h2 id="limits-title"><Icon name="shield" />Phân quyền &amp; giới hạn</h2>
        <ul>
          <li>Đây là trang công khai, không yêu cầu đăng nhập để tìm hiểu.</li>
          <li>Thuê GPU, cung cấp GPU và xem kết quả theo quyền của từng tài khoản.</li>
          <li>Nền tảng chỉ hỗ trợ Job mô phỏng theo cấu hình cho phép, không chạy mã tùy ý.</li>
        </ul>
      </Surface>
    </div>
  );
}

function LoginPage({ session, reason }: { session: SessionStore; reason?: SignedOutReason }) {
  const [requestOpen, setRequestOpen] = useState(false);
  const [requestBusy, setRequestBusy] = useState(false);
  const [requestMessage, setRequestMessage] = useState<string | null>(null);

  async function requestAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    setRequestBusy(true);
    setRequestMessage(null);
    try {
      const result = await requestLocalDemoAccount({
        login_name: String(form.get("login_name") ?? ""),
        role: String(form.get("role") ?? "CLIENT") as "CLIENT" | "WORKER",
        display_name: String(form.get("display_name") ?? ""),
        email: String(form.get("email") ?? "").trim(),
      });
      setRequestMessage(`Đã gửi yêu cầu ${result.id}. Admin sẽ thông báo qua email sau khi duyệt.`);
      element.reset();
    } catch (error) {
      setRequestMessage(error instanceof LocalDemoAccountsError ? error.message : "Không gửi được yêu cầu tài khoản.");
    } finally {
      setRequestBusy(false);
    }
  }

  return (
    <>
      <Breadcrumbs items={["Trang chủ", "Đăng nhập"]} />
      <div className="fx-login">
        <div className="fx-login-art" aria-hidden="true">
          <div className="fx-login-network" />
          <FoxMark className="fx-login-mark" />
          <strong>Foxism</strong>
          <span>GPU Marketplace</span>
        </div>
        <Surface className="fx-login-panel" aria-label="Đăng nhập vào Foxism">
          <LoginForm store={session} reason={reason} />
          {config.localDemoAccountsEnabled && (
            <section className="fx-account-request" aria-label="Yêu cầu tạo tài khoản">
              <button type="button" className="fx-button" onClick={() => setRequestOpen((open) => !open)}>
                {requestOpen ? "Đóng yêu cầu tài khoản" : "Đăng ký bằng cách gửi yêu cầu Admin"}
              </button>
              {requestOpen && (
                <form onSubmit={requestAccount}>
                  <label>Tên đăng nhập
                    <input name="login_name" minLength={3} maxLength={80} autoComplete="username" required />
                  </label>
                  <label>Vai trò cần tạo
                    <select name="role" defaultValue="CLIENT">
                      <option value="CLIENT">Client</option>
                      <option value="WORKER">Worker</option>
                    </select>
                  </label>
                  <label>Tên hiển thị
                    <input name="display_name" minLength={1} maxLength={160} required />
                  </label>
                  <label>Email nhận thông báo
                    <input name="email" type="email" autoComplete="email" maxLength={254} placeholder="ten@example.com" required />
                  </label>
                  <p className="fx-hint">Admin sẽ gửi thông báo về email này sau khi duyệt và tạo tài khoản.</p>
                  <button type="submit" className="fx-button fx-button--primary" disabled={requestBusy}>
                    {requestBusy ? "Đang gửi…" : "Gửi yêu cầu"}
                  </button>
                </form>
              )}
              {requestMessage && <p role="status">{requestMessage}</p>}
            </section>
          )}
        </Surface>
      </div>
    </>
  );
}

export function PublicPages({ view, session, reason }: { view: PublicView; session: SessionStore; reason?: SignedOutReason }) {
  return (
    <PublicShell view={view}>
      {view === "home" ? <LandingPage /> : view === "explorer" ? <ExplorerPage /> : view === "activate-account" ? <LocalAccountActivation /> : <LoginPage session={session} reason={reason} />}
    </PublicShell>
  );
}
