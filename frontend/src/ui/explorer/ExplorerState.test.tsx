import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ExplorerStatePanel } from "./ExplorerState";

afterEach(cleanup);

describe("ExplorerStatePanel", () => {
  it("announces loading accessibly and marks the view busy", () => {
    render(<ExplorerStatePanel state="loading" />);

    const status = screen.getByRole("status");
    expect(status).toHaveAttribute("aria-live", "polite");
    expect(status).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("heading", { name: "Loading verified network data" })).toBeInTheDocument();
  });

  it("shows an unavailable setup state without claiming network data", () => {
    render(<ExplorerStatePanel state="unavailable" />);

    expect(screen.getByRole("heading", { name: "Network connection is not configured" })).toBeInTheDocument();
    expect(screen.getByText("This view stays empty until the approved network read service and manifest are ready.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("announces an error and invokes an accessible retry action", () => {
    const onRetry = vi.fn();
    render(<ExplorerStatePanel state="error" onRetry={onRetry} />);

    expect(screen.getByRole("alert")).toHaveAttribute("aria-live", "assertive");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("distinguishes a valid empty result from unavailable data", () => {
    render(<ExplorerStatePanel state="empty" />);

    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "false");
    expect(screen.getByRole("heading", { name: "No indexed activity yet" })).toBeInTheDocument();
  });

  it("keeps the decorative symbol out of the accessibility tree", () => {
    render(<ExplorerStatePanel state="empty" />);

    expect(screen.getByText("◇")).toHaveAttribute("aria-hidden", "true");
  });
});
