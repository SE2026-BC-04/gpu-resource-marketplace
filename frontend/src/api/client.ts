import { config } from "../config";

export interface ApiLiveness {
  status: "ok";
}

export type ApiReadinessComponent = "database" | "auth_schema" | "callback_cleanup";
export type ApiReadinessState = "ok" | "unavailable" | "unresolved";

export interface ApiReadiness {
  status: "ready" | "not_ready";
  components: Partial<Record<ApiReadinessComponent, ApiReadinessState>> & { database: ApiReadinessState };
}

// Operational endpoint only. Business DTOs/routes will follow the approved API contract.
export async function getApiLiveness(signal?: AbortSignal): Promise<ApiLiveness> {
  const response = await fetch(`${config.apiBaseUrl}/health/live`, { signal });
  if (!response.ok) throw new Error(`API health request failed (${response.status})`);
  const payload: unknown = await response.json();
  if (typeof payload !== "object" || payload === null || !("status" in payload) || payload.status !== "ok") {
    throw new Error("API health response is invalid");
  }
  return { status: "ok" };
}

const READINESS_COMPONENTS: readonly ApiReadinessComponent[] = [
  "database",
  "auth_schema",
  "callback_cleanup",
];
const READINESS_STATES: readonly string[] = ["ok", "unavailable", "unresolved"];

export async function getApiReadiness(signal?: AbortSignal): Promise<ApiReadiness> {
  const response = await fetch(`${config.apiBaseUrl}/health/ready`, {
    signal,
    cache: "no-store",
    credentials: "omit",
  });
  if (response.status !== 200 && response.status !== 503) {
    throw new Error(`API readiness request failed (${response.status})`);
  }

  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new Error("API readiness response is invalid");
  }

  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("API readiness response is invalid");
  }
  const record = payload as Record<string, unknown>;
  if (Object.keys(record).some((key) => key !== "status" && key !== "components")) {
    throw new Error("API readiness response is invalid");
  }
  if (record.status !== (response.status === 200 ? "ready" : "not_ready")) {
    throw new Error("API readiness response is invalid");
  }
  if (typeof record.components !== "object" || record.components === null || Array.isArray(record.components)) {
    throw new Error("API readiness response is invalid");
  }

  const componentRecord = record.components as Record<string, unknown>;
  const componentNames = Object.keys(componentRecord);
  if (
    !Object.hasOwn(componentRecord, "database") ||
    componentNames.some((name) => !READINESS_COMPONENTS.includes(name as ApiReadinessComponent)) ||
    componentNames.some((name) => {
      const state = componentRecord[name];
      return typeof state !== "string" || !READINESS_STATES.includes(state);
    })
  ) {
    throw new Error("API readiness response is invalid");
  }

  const components = componentRecord as ApiReadiness["components"];
  const hasUnavailableComponent = Object.values(components).some((state) => state !== "ok");
  if ((record.status === "ready") === hasUnavailableComponent) {
    throw new Error("API readiness response is invalid");
  }

  return { status: record.status as ApiReadiness["status"], components };
}
