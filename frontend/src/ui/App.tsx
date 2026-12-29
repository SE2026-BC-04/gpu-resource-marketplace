import { useMemo, useSyncExternalStore } from "react";

import type { AuthUser } from "../api/auth";
import { createAdminDashboardApi } from "../api/adminDashboard";
import { getApiReadiness } from "../api/client";
import { createDisputesApi } from "../api/disputes";
import { createJobSubmissionAttempt, createJobsApi } from "../api/jobs";
import { createSessionListingsApi } from "../api/listings";
import type { SessionStore } from "../api/session";
import { createAuthorizedFetch } from "../api/authorizedFetch";
import { createLocalDemoAccountsApi } from "../api/localDemoAccounts";
import { getLocalWalletProvider, payLocalEscrow, readLocalJobPayment, readLocalWalletOverview, WalletPaymentError } from "../api/walletPayment";
import type { WalletPaymentProgress, WalletPaymentResult, WalletPaymentStatus } from "../api/walletPayment";
import { config } from "../config";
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
import { activeJobStatusFromHash, jobIdFromHash, listingScopeFromHash, publicViewFromHash, rentalListingFromHash, routeFromHash, terminalJobStatusFromHash } from "./shell/routes";

function subscribeToRoute(onChange: () => void) {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

function getRouteSnapshot() {
  return window.location.hash;
}

function WorkspaceContent({ route, hash, session, user, selectedJobId, initialListingId, listingScope }: { route: AppRoute; hash: string; session: SessionStore; user: AuthUser; selectedJobId: string | null; initialListingId: string | null; listingScope: "mine" | "marketplace" }) {
  const jobsApi = useMemo(() => createJobsApi(session), [session]);
  const listingsApi = useMemo(() => createSessionListingsApi(session), [session]);
  const disputesApi = useMemo(() => createDisputesApi(session), [session]);
  const adminDashboardApi = useMemo(() => createAdminDashboardApi(session), [session]);
  const demoAccountsApi = useMemo(() => config.localDemoAccountsEnabled ? createLocalDemoAccountsApi(session) : undefined, [session]);
  const onPaidSubmit = useMemo(() => config.walletPaymentTestEnabled
    ? async (attempt: ReturnType<typeof createJobSubmissionAttempt>, onProgress: WalletPaymentProgress): Promise<WalletPaymentResult> => {
      const provider = getLocalWalletProvider();
      if (!provider) throw new WalletPaymentError("Cài ví trình duyệt và kết nối mạng Anvil local trước.");
      return payLocalEscrow({
        provider,
        onProgress,
        send: createAuthorizedFetch(session),
        intent: { ...attempt.request, idempotency_key: attempt.key },
      });
    }
    : undefined, [session]);
  const walletOverviewReader = useMemo(() => config.walletPaymentTestEnabled
    ? (signal: AbortSignal) => readLocalWalletOverview(createAuthorizedFetch(session), signal)
    : undefined, [session]);
  const localPaymentReader = useMemo(() => config.walletPaymentTestEnabled
    ? (jobId: string): Promise<WalletPaymentStatus | null> => readLocalJobPayment({
      jobId,
      send: createAuthorizedFetch(session),
    })
    : undefined, [session]);
  const localDemo = config.localDemoAccountsEnabled || config.walletPaymentTestEnabled;
  const activeStatus = localDemo ? activeJobStatusFromHash(hash) : undefined;
  const historyStatus = localDemo ? terminalJobStatusFromHash(hash) : undefined;
  if (route === "explorer") return <ExplorerPage />;
  if (route === "listings") return <SessionListingsPage key={listingScope} session={session} initialScope={listingScope} />;
  if (route === "jobs") return <SessionJobsPage key={activeStatus} initialActiveStatus={activeStatus} session={session} selectedJobId={selectedJobId} initialListingId={initialListingId} onPaidSubmit={onPaidSubmit} readLocalPayment={localPaymentReader} />;
  if (route === "history") return <JobHistoryPage key={historyStatus} initialFilter={historyStatus} api={jobsApi} disputesApi={disputesApi} user={user} exportAction={<JobHistoryExportAction session={session} user={user} />} />;

  if (user.role === "CLIENT") return <ClientDashboard api={jobsApi} user={user} readWallet={walletOverviewReader} />;
  if (user.role === "ADMIN") return <AdminDashboard activeJobsOnly={localDemo} api={adminDashboardApi} readinessApi={getApiReadiness} demoAccountsApi={demoAccountsApi} jobsApi={jobsApi} listingsApi={listingsApi} />;
  return <WorkerDashboard activeJobsOnly={localDemo} key={user.id} jobsApi={jobsApi} listingsApi={listingsApi} />;
}

export function App({ session }: { session: SessionStore }) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const hash = useSyncExternalStore(subscribeToRoute, getRouteSnapshot, () => "");
  const route = routeFromHash(hash);

  if (state.status === "restoring") {
    return <main className="auth-session-restore" role="status">Đang xác minh phiên đăng nhập…</main>;
  }

  if (config.localDemoAccountsEnabled && hash.split("?", 1)[0] === "#/activate-account") {
    return <PublicPages view="activate-account" session={session} />;
  }

  if (state.status === "signed-out") {
    return <PublicPages view={publicViewFromHash(hash, state.reason !== undefined)} session={session} reason={state.reason} />;
  }

  const listingScope = listingScopeFromHash(hash);
  return (
    <AppShell route={route} listingScope={listingScope} user={state.user} session={session}>
      <WorkspaceContent hash={hash} route={route} session={session} user={state.user} selectedJobId={jobIdFromHash(hash)} initialListingId={rentalListingFromHash(hash)} listingScope={listingScope} />
    </AppShell>
  );
}
