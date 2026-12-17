import { StatusPill, Surface } from "../design-system/components";

export type ExplorerViewState = "loading" | "unavailable" | "error" | "empty";

const stateCopy: Record<ExplorerViewState, {
  label: string;
  title: string;
  description: string;
  tone: "pending" | "error" | "info";
}> = {
  loading: {
    label: "Loading",
    title: "Loading verified network data",
    description: "Explorer data is being retrieved from the approved network read service.",
    tone: "pending",
  },
  unavailable: {
    label: "Setup pending",
    title: "Network connection is not configured",
    description: "No chain, wallet, token or transaction data is available in this preview.",
    tone: "pending",
  },
  error: {
    label: "Unable to load",
    title: "Explorer data could not be loaded",
    description: "The network read service did not return data. Try again later.",
    tone: "error",
  },
  empty: {
    label: "No activity yet",
    title: "No indexed activity yet",
    description: "The approved network read service returned no activity for this view.",
    tone: "info",
  },
};

export function ExplorerStatePanel({
  state,
  onRetry,
}: {
  state: ExplorerViewState;
  onRetry?: () => void;
}) {
  const copy = stateCopy[state];
  const isError = state === "error";

  return (
    <Surface
      className={`fx-explorer-state fx-explorer-state--${state}`}
      role={isError ? "alert" : "status"}
      aria-live={isError ? "assertive" : "polite"}
      aria-busy={state === "loading"}
    >
      <div className="fx-explorer-state__symbol" aria-hidden="true">◇</div>
      <div className="fx-explorer-state__content">
        <StatusPill tone={copy.tone} dot={state === "loading"}>{copy.label}</StatusPill>
        <h2>{copy.title}</h2>
        <p>{copy.description}</p>
        {state === "unavailable" && (
          <p className="fx-explorer-state__note">
            This view stays empty until the approved network read service and manifest are ready.
          </p>
        )}
        {isError && onRetry && (
          <button className="fx-explorer-state__retry" type="button" onClick={onRetry}>
            Try again
          </button>
        )}
      </div>
    </Surface>
  );
}
