export const APP_ROUTES = ["workspace", "listings", "jobs", "explorer"] as const;
export type AppRoute = (typeof APP_ROUTES)[number];

const validRoutes = new Set<string>(APP_ROUTES);

export function routeFromHash(hash: string): AppRoute {
  const candidate = hash.replace(/^#\/?/, "").split(/[/?]/, 1)[0] ?? "";
  return validRoutes.has(candidate) ? candidate as AppRoute : "workspace";
}

export function routeHref(route: AppRoute): string {
  return "#/" + route;
}

export const ROUTE_LABELS: Record<AppRoute, string> = {
  workspace: "Workspace",
  listings: "GPU Listings",
  jobs: "My Jobs",
  explorer: "Explorer",
};

