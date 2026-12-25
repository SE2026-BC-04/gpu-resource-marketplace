import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";

import { AuthApiError, isAbortError } from "../../api/auth";
import type { SessionStore, SignedOutReason } from "../../api/session";
import { Icon } from "../design-system/icons";
import "./auth.css";

const notices: Record<SignedOutReason, string> = {
  "signed-out": "Bạn đã đăng xuất.",
  expired: "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
  unauthorized: "Phiên đăng nhập không còn hợp lệ. Vui lòng đăng nhập lại.",
};

// Same edge set the API trims (ASCII SP/HT/LF/CR, DEC-P1-03); other Unicode spaces are kept.
const blank = /^[ \t\n\r]*$/;

/** Login + /me must finish within this time, otherwise the attempt is aborted. */
export const SIGN_IN_TIMEOUT_MS = 15_000;

interface Props {
  store: SessionStore;
  reason?: SignedOutReason;
}

export function LoginForm({ store, reason }: Props) {
  const id = useId();
  const [loginName, setLoginName] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const attempt = useRef<{ controller: AbortController; timedOut: boolean } | null>(null);

  // Leaving the form (signed in elsewhere, unmount) cancels any request still in flight.
  useEffect(() => () => attempt.current?.controller.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (blank.test(loginName) || password === "") {
      setError("Vui lòng nhập tên đăng nhập và mật khẩu.");
      return;
    }
    setBusy(true);
    setError(null);
    const current = { controller: new AbortController(), timedOut: false };
    attempt.current = current;
    const timer = setTimeout(() => {
      current.timedOut = true;
      current.controller.abort();
    }, SIGN_IN_TIMEOUT_MS);
    try {
      await store.signIn(loginName, password, current.controller.signal);
    } catch (failure) {
      if (isAbortError(failure)) {
        // A user cancel is silent; a timeout gets its own fixed message.
        if (current.timedOut) setError(new AuthApiError("TIMEOUT", 0).message);
      } else {
        // AuthApiError messages are fixed texts; anything else gets a generic one.
        setError(failure instanceof AuthApiError ? failure.message : "Không thể đăng nhập lúc này.");
      }
    } finally {
      clearTimeout(timer);
      if (attempt.current === current) attempt.current = null;
      setVisible(false);
      setPassword(""); // do not keep the password in component state after an attempt
      setBusy(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={submit} noValidate aria-labelledby={`${id}-title`}>
      <h1 id={`${id}-title`}>Đăng nhập</h1>
      {reason && !error && <p className="auth-notice" role="status">{notices[reason]}</p>}
      <label htmlFor={`${id}-login`}>Tên đăng nhập</label>
      <div className="auth-field">
        <Icon name="user" />
        <input
          id={`${id}-login`} name="login_name" autoComplete="username" spellCheck={false} autoCapitalize="none"
          value={loginName} onChange={(event) => setLoginName(event.target.value)} disabled={busy}
        />
      </div>
      <label htmlFor={`${id}-password`}>Mật khẩu</label>
      <div className="auth-field">
        <Icon name="lock" />
        <input
          id={`${id}-password`} name="password" type={visible ? "text" : "password"} autoComplete="current-password"
          value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy}
        />
        <button type="button" onClick={() => setVisible((shown) => !shown)} disabled={busy}>
          <Icon name={visible ? "eye" : "eyeOff"} />
          <span className="fx-visually-hidden">{visible ? "Ẩn mật khẩu" : "Hiện mật khẩu"}</span>
        </button>
      </div>
      {error && <p className="auth-error" role="alert">{error}</p>}
      <div className="auth-actions">
        <button type="submit" className="fx-button fx-button--primary" disabled={busy}>{busy ? "Đang đăng nhập…" : "Đăng nhập"}</button>
        {busy && (
          <button type="button" className="fx-button" onClick={() => attempt.current?.controller.abort()}>Hủy</button>
        )}
      </div>
      <p className="auth-expiry"><Icon name="info" />Phiên đăng nhập có thời hạn; vui lòng đăng nhập lại khi hết phiên.</p>
    </form>
  );
}
