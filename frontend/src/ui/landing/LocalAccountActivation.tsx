import { useState } from "react";
import type { FormEvent } from "react";

import { activateLocalDemoAccount, LocalDemoAccountsError } from "../../api/localDemoAccounts";
import { Breadcrumbs, Surface } from "../design-system/components";

export function LocalAccountActivation() {
  const params = new URLSearchParams(window.location.hash.split("?", 2)[1]);
  const userId = params.get("user_id");
  const token = params.get("token");
  const [busy, setBusy] = useState(false);
  const [activated, setActivated] = useState(false);
  const [error, setError] = useState("");

  async function activate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !userId || !token) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const password = String(data.get("password") ?? "");
    if (password !== data.get("confirmation")) {
      setError("Hai mật khẩu chưa khớp.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await activateLocalDemoAccount({ user_id: userId, token, password });
      form.reset();
      setActivated(true);
    } catch (caught) {
      setError(caught instanceof LocalDemoAccountsError ? caught.message : "Chưa đặt được mật khẩu. Vui lòng thử lại.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Breadcrumbs items={["Trang chủ", "Đặt mật khẩu"]} />
      <Surface className="fx-login-panel">
        <h1>Đặt mật khẩu Foxism</h1>
        {activated ? (
          <p role="status">Bạn đã đặt mật khẩu. <a href="#/login">Đăng nhập Foxism</a></p>
        ) : !userId || !token ? (
          <p role="alert">Liên kết đặt mật khẩu không hợp lệ.</p>
        ) : (
          <form className="auth-form" onSubmit={(event) => void activate(event)}>
            <label htmlFor="activation-password">Mật khẩu mới</label>
            <div className="auth-field"><input id="activation-password" name="password" type="password" autoComplete="new-password" minLength={12} maxLength={256} required /></div>
            <label htmlFor="activation-confirmation">Nhập lại mật khẩu</label>
            <div className="auth-field"><input id="activation-confirmation" name="confirmation" type="password" autoComplete="new-password" minLength={12} maxLength={256} required /></div>
            <p className="fx-hint">Dùng ít nhất 12 ký tự.</p>
            {error && <p className="auth-error" role="alert">{error}</p>}
            <button className="fx-button fx-button--primary" disabled={busy} type="submit">
              {busy ? "Đang lưu…" : "Đặt mật khẩu"}
            </button>
          </form>
        )}
      </Surface>
    </>
  );
}