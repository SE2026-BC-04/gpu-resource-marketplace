import type { SessionStore, SignedOutReason } from "../../api/session";
import { LoginForm } from "../auth/LoginForm";
import { Breadcrumbs, Notice, Surface } from "../design-system/components";
import { FoxMark, Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import { ExplorerPage } from "../explorer/ExplorerState";
import { PublicShell } from "../shell/PublicShell";
import type { PublicView } from "../shell/routes";
import "./landing.css";

const steps: { icon: IconName; title: string; text: string }[] = [
  { icon: "search", title: "1. Khám phá", text: "Tìm và so sánh các GPU phù hợp: cấu hình, số GPU còn trống, trạng thái và uy tín nhà cung cấp." },
  { icon: "layers", title: "2. Gửi Job mô phỏng", text: "Chọn Listing, số GPU và thời lượng. Hệ thống kiểm tra lại điều kiện khi nhận yêu cầu." },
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
        <p className="fx-hint"><Icon name="lock" /> Cần đăng nhập để tìm GPU, gửi Job hoặc cung cấp GPU.</p>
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
          <li>Các chức năng gửi Job, cung cấp GPU và theo dõi kết quả yêu cầu đăng nhập đúng vai trò.</li>
          <li>Nền tảng chỉ hỗ trợ Job mô phỏng theo cấu hình cho phép, không chạy mã tùy ý.</li>
        </ul>
      </Surface>
    </div>
  );
}

function LoginPage({ session, reason }: { session: SessionStore; reason?: SignedOutReason }) {
  return (
    <>
      <Breadcrumbs items={["Trang chủ", "Đăng nhập"]} />
      <div className="fx-login">
        <div className="fx-login-art" aria-hidden="true">
          <FoxMark className="fx-login-mark" />
          <strong>Foxism</strong>
          <span>GPU Marketplace</span>
        </div>
        <Surface className="fx-login-panel" aria-label="Đăng nhập vào Foxism">
          <LoginForm store={session} reason={reason} />
        </Surface>
      </div>
    </>
  );
}

export function PublicPages({ view, session, reason }: { view: PublicView; session: SessionStore; reason?: SignedOutReason }) {
  return (
    <PublicShell view={view}>
      {view === "home" ? <LandingPage /> : view === "explorer" ? <ExplorerPage /> : <LoginPage session={session} reason={reason} />}
    </PublicShell>
  );
}
