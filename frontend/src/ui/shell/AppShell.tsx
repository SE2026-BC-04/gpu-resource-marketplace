import { useState } from "react";
import type { ReactNode } from "react";

import type { AuthUser } from "../../api/auth";
import type { SessionStore } from "../../api/session";
import { AccountPanel } from "../auth/AccountPanel";
import { FoxMark, Icon } from "../design-system/icons";
import type { AppRoute } from "./routes";
import { config } from "../../config";
import { MY_LISTINGS_HREF, navigationForRole, ROLE_NAMES, routeHref } from "./routes";
import "./app-shell.css";

export function FoxismBrand({ href, label }: { href: string; label: string }) {
  return (
    <a className="fx-brand" href={href} aria-label={label}>
      <FoxMark />
      <span className="fx-brand-copy"><strong>Foxism</strong><small>GPU Marketplace</small></span>
    </a>
  );
}

export function AppShell({
  route,
  listingScope,
  user,
  session,
  children,
}: {
  route: AppRoute;
  listingScope: "mine" | "marketplace";
  user: AuthUser;
  session: SessionStore;
  children: ReactNode;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const activeHref = route === "listings" && listingScope === "mine" && user.role === "WORKER" ? MY_LISTINGS_HREF : routeHref(route);

  return (
    <div className="fx-app-shell">
      <a
        className="fx-skip-link"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        Tới nội dung chính
      </a>
      <aside className="fx-sidebar">
        <FoxismBrand href={routeHref("workspace")} label="Foxism, về trang tổng quan" />
        <button
          type="button" className="fx-menu-button" aria-expanded={menuOpen} aria-controls="fx-main-navigation"
          onClick={() => setMenuOpen((open) => !open)}
        >
          <Icon name={menuOpen ? "close" : "menu"} /><span className="fx-visually-hidden">Menu</span>
        </button>
        <p className="fx-role-card"><Icon name="user" />Vai trò: <strong>{ROLE_NAMES[user.role]}</strong></p>
        <nav id="fx-main-navigation" className={"fx-nav" + (menuOpen ? " is-open" : "")} aria-label="Điều hướng chính">
          {navigationForRole(user.role, config.localDemoAccountsEnabled || config.walletPaymentTestEnabled).map((item) => (
            <a
              key={item.href}
              className={"fx-nav-link" + (activeHref === item.href ? " is-active" : "")}
              href={item.href}
              aria-current={activeHref === item.href ? "page" : undefined}
              onClick={() => setMenuOpen(false)}
            >
              <Icon name={item.icon} />
              {item.label}
            </a>
          ))}
        </nav>
      </aside>

      <div className="fx-main-column">
        <header className="fx-topbar">
          <span className="fx-topbar-title">GPU Resource Marketplace</span>
          <div className="fx-topbar-account">
            <div className="fx-account-avatar" aria-hidden="true">{user.loginName.slice(0, 1).toUpperCase()}</div>
            <AccountPanel store={session} user={user} />
          </div>
        </header>

        <main id="main-content" className="fx-main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
