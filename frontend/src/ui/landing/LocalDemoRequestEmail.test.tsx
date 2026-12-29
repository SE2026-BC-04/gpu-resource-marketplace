import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DemoAccountRequest, LocalDemoAccountsApi } from "../../api/localDemoAccounts";
import { createSessionStore } from "../../api/session";
import { LocalDemoAccountsPanel } from "../dashboard/LocalDemoAccountsPanel";
import { PublicPages } from "./PublicPages";

vi.mock("../../config", () => ({
  config: { apiBaseUrl: "http://local-demo.test", localDemoAccountsEnabled: true },
}));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("local account request email", () => {
  it("submits the applicant email and leaves a success message", async () => {
    const send = vi.fn(async () => Response.json({ id: "demo-request" }, { status: 201 }));
    vi.stubGlobal("fetch", send);
    const session = createSessionStore({
      login: vi.fn(), me: vi.fn(), logout: vi.fn(),
    });
    render(<PublicPages view="login" session={session} />);
    fireEvent.click(screen.getByRole("button", { name: "Đăng ký bằng cách gửi yêu cầu Admin" }));
    const email = screen.getByLabelText("Email nhận thông báo");
    expect(email).toHaveAttribute("type", "email");
    expect(email).toBeRequired();
    fireEvent.change(email, { target: { value: "student@example.test" } });
    const registration = email.closest("form")!;
    fireEvent.change(registration.querySelector('[name="login_name"]')!, { target: { value: "demo_student" } });
    fireEvent.change(screen.getByLabelText("Tên hiển thị"), { target: { value: "Demo Student" } });
    fireEvent.click(screen.getByRole("button", { name: "Gửi yêu cầu" }));

    expect(await screen.findByText(/Admin sẽ thông báo qua email sau khi duyệt/)).toBeInTheDocument();
    expect(send).toHaveBeenCalledWith(expect.stringContaining("/account-requests"), expect.objectContaining({
      body: JSON.stringify({ login_name: "demo_student", role: "CLIENT", display_name: "Demo Student", email: "student@example.test" }),
    }));
    expect(email).toHaveValue("");
  });

  it("opens the automatic approval email with the activation link", async () => {
    const pending: DemoAccountRequest = {
      id: "request", login_name: "demo_student", role: "CLIENT", display_name: "Demo Student",
      email: "student+demo@example.test", status: "PENDING", created_at: "2026-12-02", created_user_id: null,
    };
    const created: DemoAccountRequest = { ...pending, status: "CREATED", created_user_id: "created" };
    const activation = "http://127.0.0.1:25174/#/activate-account?user_id=created&token=local-link";
    const api: LocalDemoAccountsApi = {
      request: vi.fn(), list: vi.fn().mockResolvedValue([pending]),
      approve: vi.fn().mockResolvedValue(created), create: vi.fn(),
      approvalMail: vi.fn().mockResolvedValue({
        recipient: pending.email, subject: "Foxism: Tài khoản đã được duyệt",
        body: "Tự đặt mật khẩu.", activation_url: activation,
      }),
    };
    render(<LocalDemoAccountsPanel api={api} />);
    expect(await screen.findByText(pending.email)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Đặt mật khẩu" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Duyệt và gửi email" }));
    const link = await screen.findByRole("link", { name: "Đặt mật khẩu" });
    expect(link).toHaveAttribute("href", activation);
    expect(api.approve).toHaveBeenCalledWith(pending.id);
    expect(api.approvalMail).toHaveBeenCalledWith(pending.id);
  });

  it("checks the password confirmation and redeems the link without a session", async () => {
    window.location.hash = "#/activate-account?user_id=created&token=local-link";
    const send = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", send);
    const session = createSessionStore({ login: vi.fn(), me: vi.fn(), logout: vi.fn() });
    render(<PublicPages view="activate-account" session={session} />);
    fireEvent.change(screen.getByLabelText("Mật khẩu mới"), { target: { value: "my-new-demo-password" } });
    fireEvent.change(screen.getByLabelText("Nhập lại mật khẩu"), { target: { value: "different-demo-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt mật khẩu" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Hai mật khẩu chưa khớp.");
    expect(send).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Nhập lại mật khẩu"), { target: { value: "my-new-demo-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Đặt mật khẩu" }));
    expect(await screen.findByRole("link", { name: "Đăng nhập Foxism" })).toHaveAttribute("href", "#/login");
    expect(send).toHaveBeenCalledWith(expect.stringContaining("/account-requests/activate"), expect.objectContaining({
      body: JSON.stringify({ user_id: "created", token: "local-link", password: "my-new-demo-password" }),
    }));
  });
});