import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { AuthApi, AuthUser } from "../../api/auth";
import { createSessionStore } from "../../api/session";
import { App } from "../App";
import { jobDetailsHref, jobIdFromHash, routeFromHash } from "./routes";

const TOKEN = "test-token";
const USER: AuthUser = {
  id: "8bf66294-daf8-42fa-a167-50a3a43b7b66",
  loginName: "demo_client_01",
  role: "CLIENT",
};

beforeEach(() => {
  window.location.hash = "";
});

afterEach(cleanup);

function signIn() {
  const api: AuthApi = {
    login: async () => ({ accessToken: TOKEN, expiresInSeconds: 900, user: USER }),
    me: async () => USER,
    logout: async () => undefined,
  };
  const session = createSessionStore(api);
  render(<App session={session} />);
  fireEvent.change(screen.getByLabelText("Tên đăng nhập"), { target: { value: USER.loginName } });
  fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: "test-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Đăng nhập" }));
  return session;
}

describe("Foxism route foundation", () => {
  it.each([
    ["#/jobs", "jobs"],
    ["#/jobs/33333333-3333-4333-8333-333333333351", "jobs"],
    ["#/history", "history"],
    ["#/listings?scope=mine", "listings"],
    ["#/explorer", "explorer"],
    ["", "workspace"],
    ["#/not-a-route", "workspace"],
  ] as const)("resolves %s to %s", (hash, expected) => {
    expect(routeFromHash(hash)).toBe(expected);
  });

  it("accepts canonical Job detail deep links and rejects malformed IDs", () => {
    const jobId = "33333333-3333-4333-8333-333333333351";
    expect(jobIdFromHash(`#/jobs/${jobId}`)).toBe(jobId);
    expect(jobDetailsHref(jobId)).toBe(`#/jobs/${jobId}`);
    expect(jobIdFromHash("#/jobs/33333333333343338333333333333351")).toBeNull();
    expect(jobIdFromHash("#/jobs/33333333-3333-1333-8333-333333333351")).toBeNull();
    expect(jobIdFromHash("#/jobs/33333333-3333-4333-8333-333333333351/extra")).toBeNull();
  });

  it("shows the App Shell and truthful Explorer setup state, then navigates locally", async () => {
    signIn();
    await screen.findByRole("heading", { name: "Client Dashboard" });
    expect(screen.getByRole("button", { name: "Export Job History (CSV)" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Explorer" }));

    expect(await screen.findByRole("heading", { name: "Blockchain Explorer" })).toBeInTheDocument();
    expect(screen.getByText("Network connection is not configured")).toBeInTheDocument();
    expect(screen.getByText("No chain, wallet, token or transaction data is available in this preview.")).toBeInTheDocument();
    expect(screen.queryByText(/block height|wallet balance|transaction count/i)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Explorer" })).toHaveAttribute("aria-current", "page");

    fireEvent.click(screen.getByRole("link", { name: "Skip to content" }));
    expect(document.activeElement).toHaveAttribute("id", "main-content");
    expect(screen.getByRole("heading", { name: "Blockchain Explorer" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("link", { name: "My Jobs" }));
    expect(await screen.findByRole("heading", { name: "My Jobs" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "My Jobs" })).toHaveAttribute("aria-current", "page");
  });

  it("exposes the truthful public Explorer route without creating an authenticated session", async () => {
    window.location.hash = "#/explorer";
    const api: AuthApi = {
      login: async () => ({ accessToken: TOKEN, expiresInSeconds: 900, user: USER }),
      me: async () => USER,
      logout: async () => undefined,
    };
    const session = createSessionStore(api);
    render(<App session={session} />);

    expect(await screen.findByRole("heading", { name: "Blockchain Explorer" })).toBeInTheDocument();
    expect(screen.getByText("Network connection is not configured")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Foxism home" })).toHaveAttribute("href", "#/");
    expect(screen.queryByRole("button", { name: "Đăng nhập" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Tài khoản hiện tại" })).not.toBeInTheDocument();
    expect(session.getState().status).toBe("signed-out");
  });

  it("links the public landing page to Explorer and gives the sign-in form a named landmark", () => {
    const api: AuthApi = {
      login: async () => ({ accessToken: TOKEN, expiresInSeconds: 900, user: USER }),
      me: async () => USER,
      logout: async () => undefined,
    };
    render(<App session={createSessionStore(api)} />);

    expect(screen.getByRole("heading", { name: "GPU Resource Marketplace" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Sign in to the marketplace" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Public Explorer" })).toHaveAttribute("href", "#/explorer");
  });
});
