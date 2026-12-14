import type { ReactNode } from "react";

import type { AuthUser } from "../../api/auth";
import type { SessionStore } from "../../api/session";
import { AccountPanel } from "../auth/AccountPanel";
import { StatusPill } from "../design-system/components";
import { JobHistoryExportAction } from "../history/JobHistoryExportAction";
import type { AppRoute } from "./routes";
import { ROUTE_LABELS, routeHref } from "./routes";
import "./app-shell.css";

const navigation: { route: AppRoute; label: string; icon: string }[] = [
  { route: "workspace", label: "Workspace", icon: "⌂" },
  { route: "listings", label: "GPU Listings", icon: "▤" },
  { route: "jobs", label: "My Jobs", icon: "◷" },
  { route: "history", label: "Job History", icon: "↺" },
  { route: "explorer", label: "Explorer", icon: "◇" },
];

export function AppShell({
  route,
  user,
  session,
  children,
}: {
  route: AppRoute;
  user: AuthUser;
  session: SessionStore;
  children: ReactNode;
}) {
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
        Skip to content
      </a>
      <aside className="fx-sidebar">
        <a className="fx-brand" href={routeHref("workspace")} aria-label="Foxism workspace home">
          <span className="fx-brand-mark" aria-hidden="true">F</span>
          <span className="fx-brand-copy"><strong>Foxism</strong><small>GPU MARKETPLACE</small></span>
        </a>
        <div className="fx-nav-label">Workspace</div>
        <nav className="fx-nav" aria-label="Main navigation">
          {navigation.map((item) => (
            <a
              key={item.route}
              className={"fx-nav-link" + (route === item.route ? " is-active" : "")}
              href={routeHref(item.route)}
              aria-current={route === item.route ? "page" : undefined}
            >
              <span className="fx-nav-icon" aria-hidden="true">{item.icon}</span>
              <span>{item.label}</span>
              {item.route === "explorer" && <span className="fx-nav-soon" aria-hidden="true">SETUP</span>}
            </a>
          ))}
        </nav>
        <JobHistoryExportAction session={session} user={user} />
        <div className="fx-sidebar-foot">
          <StatusPill tone="info" dot>Development preview</StatusPill>
          <p>Explore the marketplace workspace.</p>
        </div>
      </aside>

      <div className="fx-main-column">
        <header className="fx-topbar">
          <div className="fx-topbar-context">
            <span className="fx-topbar-kicker">GPU RESOURCE MARKETPLACE</span>
            <span className="fx-topbar-title">{ROUTE_LABELS[route]}</span>
          </div>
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

