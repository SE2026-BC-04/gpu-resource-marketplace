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
  window.location.hash = "#/login";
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
    await screen.findByRole("heading", { name: "Tổng quan" });
    fireEvent.click(screen.getByRole("link", { name: "Explorer" }));

    expect(await screen.findByRole("heading", { name: "Explorer công khai" })).toBeInTheDocument();
    expect(screen.getByText("Mạng chưa được cấu hình")).toBeInTheDocument();
    expect(screen.getByText("Chưa có dữ liệu chuỗi, ví, token hay giao dịch nào trong bản này.")).toBeInTheDocument();
    expect(screen.queryByText(/chiều cao khối|số dư|số giao dịch/i)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Explorer" })).toHaveAttribute("aria-current", "page");

    fireEvent.click(screen.getByRole("link", { name: "Tới nội dung chính" }));
    expect(document.activeElement).toHaveAttribute("id", "main-content");
    expect(screen.getByRole("heading", { name: "Explorer công khai" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("link", { name: "Job của tôi" }));
    expect(await screen.findByRole("heading", { name: "Job của tôi" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Job của tôi" })).toHaveAttribute("aria-current", "page");

    fireEvent.click(screen.getByRole("link", { name: "Lịch sử Job" }));
    expect(await screen.findByRole("button", { name: "Xuất CSV" })).toBeInTheDocument();
  });

  it("opens and closes the navigation from the menu button", async () => {
    signIn();
    const menu = await screen.findByRole("button", { name: "Menu" });
    expect(menu).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("link", { name: "Explorer" }));
    expect(menu).toHaveAttribute("aria-expanded", "false");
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

    expect(await screen.findByRole("heading", { name: "Explorer công khai" })).toBeInTheDocument();
    expect(screen.getByText("Mạng chưa được cấu hình")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Trang chủ Foxism" })).toHaveAttribute("href", "#/home");
    expect(screen.queryByRole("button", { name: "Đăng nhập" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Tài khoản hiện tại" })).not.toBeInTheDocument();
    expect(session.getState().status).toBe("signed-out");
  });

  it("shows the landing page first and opens a named sign-in landmark from it", async () => {
    window.location.hash = "";
    const api: AuthApi = {
      login: async () => ({ accessToken: TOKEN, expiresInSeconds: 900, user: USER }),
      me: async () => USER,
      logout: async () => undefined,
    };
    render(<App session={createSessionStore(api)} />);

    expect(screen.getByRole("heading", { name: /Khám phá tài nguyên GPU/ })).toBeInTheDocument();
    expect(screen.queryByLabelText("Mật khẩu")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Explorer" })).toHaveAttribute("href", "#/explorer");
    fireEvent.click(screen.getByRole("link", { name: "Đăng nhập" }));
    expect(await screen.findByRole("region", { name: "Đăng nhập vào Foxism" })).toBeInTheDocument();
  });
});
