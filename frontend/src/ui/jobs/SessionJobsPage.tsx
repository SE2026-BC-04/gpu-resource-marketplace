import { useMemo, useSyncExternalStore } from "react";

import { createJobsApi } from "../../api/jobs";
import type { ActiveJobStatus } from "../../api/jobs";
import { createJobSubmissionAttempt } from "../../api/jobs";
import { createSessionListingsApi } from "../../api/listings";
import { config } from "../../config";
import type { SessionStore } from "../../api/session";
import type { WalletPaymentProgress, WalletPaymentResult, WalletPaymentStatus } from "../../api/walletPayment";
import { JobsPage } from "./JobsPage";

/** Mount Jobs against the same volatile authentication store used by App and Listings. */
export function SessionJobsPage({ session, selectedJobId, initialListingId, onPaidSubmit, readLocalPayment, initialActiveStatus }: {
  session: SessionStore;
  selectedJobId?: string | null;
  initialListingId?: string | null;
  initialActiveStatus?: ActiveJobStatus;
  onPaidSubmit?: (attempt: ReturnType<typeof createJobSubmissionAttempt>, onProgress: WalletPaymentProgress) => Promise<WalletPaymentResult>;
  readLocalPayment?: (jobId: string) => Promise<WalletPaymentStatus | null>;
}) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const api = useMemo(() => createJobsApi(session), [session]);
  const listingsApi = useMemo(() => createSessionListingsApi(session), [session]);
  if (state.status !== "signed-in") return null;
  const localDemo = config.localDemoAccountsEnabled || config.walletPaymentTestEnabled;
  return <JobsPage api={api} listingsApi={listingsApi} user={state.user} allowSubmit selectedJobId={selectedJobId} initialListingId={initialListingId} onPaidSubmit={onPaidSubmit} readLocalPayment={readLocalPayment} localJobNamesEnabled={localDemo} activeJobsOnly={localDemo} initialActiveStatus={initialActiveStatus} />;
}
