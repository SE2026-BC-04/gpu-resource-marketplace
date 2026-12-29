import type { UserRole } from "../../api/auth";
import type { IconName } from "../design-system/icons";

export const APP_ROUTES = ["workspace", "listings", "jobs", "history", "explorer"] as const;
export type AppRoute = (typeof APP_ROUTES)[number];
export type PublicView = "home" | "login" | "explorer" | "activate-account";

const JOB_ID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const validRoutes = new Set<string>(APP_ROUTES);

function firstSegment(hash: string): string {
  return hash.replace(/^#\/?/, "").split(/[/?]/, 1)[0] ?? "";
}

export function routeFromHash(hash: string): AppRoute {
  const candidate = firstSegment(hash);
  return validRoutes.has(candidate) ? candidate as AppRoute : "workspace";
}

export function routeHref(route: AppRoute): string {
  return "#/" + route;
}

/**
 * What a signed-out visitor sees. Any workspace address asks for sign-in and keeps its hash, so the
 * page opens after Login. A session that just ended (`hasNotice`) shows its reason on Login too.
 */
export function publicViewFromHash(hash: string, hasNotice: boolean): PublicView {
  const segment = firstSegment(hash);
  if (segment === "explorer" || segment === "home") return segment;
  return segment === "" && !hasNotice ? "home" : "login";
}

type TerminalJobStatus = "COMPLETED" | "FAILED" | "CANCELLED";

export function activeJobStatusFromHash(hash: string): "QUEUED" | "RUNNING" | undefined {
  const status = new URLSearchParams(hash.split("?", 2)[1]).get("status");
  return status === "QUEUED" || status === "RUNNING" ? status : undefined;
}

export function terminalJobStatusFromHash(hash: string): TerminalJobStatus | undefined {
  const status = new URLSearchParams(hash.split("?", 2)[1]).get("status");
  return status === "COMPLETED" || status === "FAILED" || status === "CANCELLED" ? status : undefined;
}
export function listingScopeFromHash(hash: string): "mine" | "marketplace" {
  if (routeFromHash(hash) !== "listings") return "marketplace";
  const query = hash.split("?", 2)[1];
  return query && new URLSearchParams(query).get("scope") === "mine" ? "mine" : "marketplace";
}

export function jobIdFromHash(hash: string): string | null {
  const path = hash.replace(/^#\/?/, "").split(/[?]/, 1)[0] ?? "";
  const match = /^jobs\/([^/]+)$/.exec(path);
  return match && JOB_ID_V4.test(match[1]) ? match[1] : null;
}

export function jobDetailsHref(jobId: string): string {
  if (!JOB_ID_V4.test(jobId)) throw new TypeError("jobId must be a canonical lowercase UUIDv4");
  return `#/jobs/${jobId}`;
}

export function rentalListingFromHash(hash: string): string | null {
  if (routeFromHash(hash) !== "jobs" || jobIdFromHash(hash)) return null;
  const listingId = new URLSearchParams(hash.split("?", 2)[1]).get("listing");
  return listingId && JOB_ID_V4.test(listingId) ? listingId : null;
}

export const MY_LISTINGS_HREF = "#/listings?scope=mine";

export const ROLE_NAMES: Record<UserRole, string> = { CLIENT: "Client", WORKER: "Worker", ADMIN: "Admin" };

export interface NavigationItem { route: AppRoute; href: string; label: string; icon: IconName }

const jobLabels: Record<UserRole, string> = { CLIENT: "Thuê GPU", WORKER: "Job được giao", ADMIN: "Tất cả Job" };

export function jobsPageTitle(role: UserRole, activeJobsOnly: boolean): string {
  return activeJobsOnly && role === "ADMIN" ? "Job đang hoạt động" : jobLabels[role];
}

export function navigationForRole(role: UserRole, activeJobsOnly = false): NavigationItem[] {
  return [
    { route: "workspace", href: routeHref("workspace"), label: "Tổng quan", icon: "home" },
    ...(role === "WORKER" ? [{ route: "listings", href: MY_LISTINGS_HREF, label: "Listing của tôi", icon: "server" } as const] : []),
    { route: "listings", href: routeHref("listings"), label: "Chợ GPU", icon: "layers" },
    { route: "jobs", href: routeHref("jobs"), label: jobsPageTitle(role, activeJobsOnly), icon: "briefcase" },
    { route: "history", href: routeHref("history"), label: "Lịch sử Job", icon: "history" },
    { route: "explorer", href: routeHref("explorer"), label: "Explorer", icon: "globe" },
  ];
}
