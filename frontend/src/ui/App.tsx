import { useMemo, useSyncExternalStore } from "react";

import type { AuthUser } from "../api/auth";
import { createAdminDashboardApi } from "../api/adminDashboard";
import { getApiReadiness } from "../api/client";
import { createDisputesApi } from "../api/disputes";
import { createJobsApi } from "../api/jobs";
import { createSessionListingsApi } from "../api/listings";
import type { SessionStore } from "../api/session";
import { AdminDashboard } from "./dashboard/AdminDashboard";
import { ClientDashboard } from "./dashboard/ClientDashboard";
import { WorkerDashboard } from "./dashboard/WorkerDashboard";
import { ExplorerPage } from "./explorer/ExplorerState";
import { JobHistoryExportAction } from "./history/JobHistoryExportAction";
import { JobHistoryPage } from "./history/JobHistoryPage";
import { PublicPages } from "./landing/PublicPages";
import { SessionJobsPage } from "./jobs/SessionJobsPage";
import { SessionListingsPage } from "./listings/SessionListingsPage";
import { AppShell } from "./shell/AppShell";
import type { AppRoute } from "./shell/routes";
import { jobIdFromHash, listingScopeFromHash, publicViewFromHash, routeFromHash } from "./shell/routes";

function subscribeToRoute(onChange: () => void) {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

function getRouteSnapshot() {
  return window.location.hash;
}

function WorkspaceContent({ route, session, user, selectedJobId, listingScope }: { route: AppRoute; session: SessionStore; user: AuthUser; selectedJobId: string | null; listingScope: "mine" | "marketplace" }) {
  const jobsApi = useMemo(() => createJobsApi(session), [session]);
  const listingsApi = useMemo(() => createSessionListingsApi(session), [session]);
  const disputesApi = useMemo(() => createDisputesApi(session), [session]);
  const adminDashboardApi = useMemo(() => createAdminDashboardApi(session), [session]);
  if (route === "explorer") return <ExplorerPage />;
  if (route === "listings") return <SessionListingsPage key={listingScope} session={session} initialScope={listingScope} />;
  if (route === "jobs") return <SessionJobsPage session={session} selectedJobId={selectedJobId} />;
  if (route === "history") return <JobHistoryPage api={jobsApi} disputesApi={disputesApi} user={user} exportAction={<JobHistoryExportAction session={session} user={user} />} />;

  if (user.role === "CLIENT") return <ClientDashboard api={jobsApi} user={user} />;
  if (user.role === "ADMIN") return <AdminDashboard api={adminDashboardApi} readinessApi={getApiReadiness} />;
  return <WorkerDashboard key={user.id} jobsApi={jobsApi} listingsApi={listingsApi} />;
}

export function App({ session }: { session: SessionStore }) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const hash = useSyncExternalStore(subscribeToRoute, getRouteSnapshot, () => "");
  const route = routeFromHash(hash);

  if (state.status !== "signed-in") {
    return <PublicPages view={publicViewFromHash(hash, state.reason !== undefined)} session={session} reason={state.reason} />;
  }

  const listingScope = listingScopeFromHash(hash);
  return (
    <AppShell route={route} listingScope={listingScope} user={state.user} session={session}>
      <WorkspaceContent route={route} session={session} user={state.user} selectedJobId={jobIdFromHash(hash)} listingScope={listingScope} />
    </AppShell>
  );
}
