export const APP_ROUTES = ["workspace", "listings", "jobs", "history", "explorer"] as const;
export type AppRoute = (typeof APP_ROUTES)[number];

const JOB_ID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const validRoutes = new Set<string>(APP_ROUTES);

export function routeFromHash(hash: string): AppRoute {
  const candidate = hash.replace(/^#\/?/, "").split(/[/?]/, 1)[0] ?? "";
  return validRoutes.has(candidate) ? candidate as AppRoute : "workspace";
}

export function routeHref(route: AppRoute): string {
  return "#/" + route;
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

export const ROUTE_LABELS: Record<AppRoute, string> = {
  workspace: "Workspace",
  listings: "GPU Listings",
  jobs: "My Jobs",
  history: "Job History",
  explorer: "Explorer",
};

