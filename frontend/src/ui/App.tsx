import { useMemo, useSyncExternalStore } from "react";

import type { AuthUser } from "../api/auth";
import { createAdminDashboardApi } from "../api/adminDashboard";
import { getApiReadiness } from "../api/client";
import { createDisputesApi } from "../api/disputes";
import { createJobsApi } from "../api/jobs";
import type { SessionStore } from "../api/session";
import { PageIntro, StatusPill, Surface } from "./design-system/components";
import { ClientDashboard } from "./dashboard/ClientDashboard";
import { AdminDashboard } from "./dashboard/AdminDashboard";
import { JobHistoryPage } from "./history/JobHistoryPage";
import { LandingPage, PublicExplorerPage } from "./landing/LandingPage";
import { SessionJobsPage } from "./jobs/SessionJobsPage";
import { SessionListingsPage } from "./listings/SessionListingsPage";
import { AppShell } from "./shell/AppShell";
import type { AppRoute } from "./shell/routes";
import { jobIdFromHash, listingScopeFromHash, routeFromHash } from "./shell/routes";
import "./auth/auth.css";
import "./explorer.css";

function subscribeToRoute(onChange: () => void) {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

function getRouteSnapshot() {
  return window.location.hash;
}

function ExplorerPage() {
  return (
    <>
      <PageIntro
        eyebrow="Network view"
        title="Blockchain Explorer"
        description="The explorer will show verified network data after its RPC and chain manifest are approved."
      />
      <Surface className="fx-explorer-pending">
        <div className="fx-explorer-symbol" aria-hidden="true">◇</div>
        <div>
          <StatusPill tone="pending" dot>Setup pending</StatusPill>
          <h2>Network connection is not configured</h2>
          <p>No chain, wallet, token or transaction data is available in this preview.</p>
          <p className="fx-explorer-note">This view stays empty until the approved RPC and manifest are ready.</p>
        </div>
      </Surface>
    </>
  );
}

function WorkspaceContent({ route, session, user, selectedJobId, listingScope }: { route: AppRoute; session: SessionStore; user: AuthUser; selectedJobId: string | null; listingScope: "mine" | "marketplace" }) {
  const jobsApi = useMemo(() => createJobsApi(session), [session]);
  const disputesApi = useMemo(() => createDisputesApi(session), [session]);
  const adminDashboardApi = useMemo(() => createAdminDashboardApi(session), [session]);
  if (route === "explorer") return <ExplorerPage />;
  if (route === "listings") return <SessionListingsPage key={listingScope} session={session} initialScope={listingScope} />;
  if (route === "jobs") return <SessionJobsPage session={session} selectedJobId={selectedJobId} />;
  if (route === "history") return <JobHistoryPage api={jobsApi} disputesApi={disputesApi} user={user} />;

  if (user.role === "CLIENT") return <ClientDashboard api={jobsApi} user={user} />;
  if (user.role === "ADMIN") return <AdminDashboard api={adminDashboardApi} readinessApi={getApiReadiness} />;

  return (
    <div className="fx-workspace-grid">
      <PageIntro
        eyebrow="Your workspace"
        title="Overview"
        description="Browse GPU Listings and keep track of your Jobs in one place."
      />
      <SessionListingsPage session={session} />
      <SessionJobsPage session={session} />
    </div>
  );
}

export function App({ session }: { session: SessionStore }) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const hash = useSyncExternalStore(subscribeToRoute, getRouteSnapshot, () => "");
  const route = routeFromHash(hash);

  if (state.status !== "signed-in") {
    if (route === "explorer") return <PublicExplorerPage><ExplorerPage /></PublicExplorerPage>;
    return <LandingPage session={session} reason={state.reason} />;
  }

  return (
    <AppShell route={route} user={state.user} session={session}>
      <WorkspaceContent route={route} session={session} user={state.user} selectedJobId={jobIdFromHash(hash)} listingScope={listingScopeFromHash(hash)} />
    </AppShell>
  );
}
