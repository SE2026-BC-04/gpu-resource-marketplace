import { useMemo, useSyncExternalStore } from "react";

import { createJobsApi } from "../../api/jobs";
import { createSessionListingsApi } from "../../api/listings";
import type { SessionStore } from "../../api/session";
import { JobsPage } from "./JobsPage";

/** Mount Jobs against the same volatile authentication store used by App and Listings. */
export function SessionJobsPage({ session, selectedJobId }: { session: SessionStore; selectedJobId?: string | null }) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const api = useMemo(() => createJobsApi(session), [session]);
  const listingsApi = useMemo(() => createSessionListingsApi(session), [session]);
  if (state.status !== "signed-in") return null;
  return <JobsPage api={api} listingsApi={listingsApi} user={state.user} allowSubmit selectedJobId={selectedJobId} />;
}
