import { createAuthorizedFetch } from "./authorizedFetch";
import type { SessionStore } from "./session";
import { config } from "../config";

export type DemoAccountRole = "CLIENT" | "WORKER" | "ADMIN";
export type RequestedDemoRole = Exclude<DemoAccountRole, "ADMIN">;

export interface DemoAccountRequest {
  id: string;
  login_name: string;
  role: RequestedDemoRole;
  email: string;
  display_name: string;
  status: "PENDING" | "CREATED";
  created_at: string;
  created_user_id: string | null;
}

export interface LocalApprovalMail {
  recipient: string;
  subject: string;
  body: string;
  activation_url: string;
}

export interface DemoAccountInput {
  login_name: string;
  role: DemoAccountRole;
  display_name: string;
  password: string;
}

export class LocalDemoAccountsError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = "LocalDemoAccountsError";
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function payload(response: Response): Promise<unknown> {
  try { return await response.json(); } catch { return null; }
}

function safeError(response: Response): LocalDemoAccountsError {
  return new LocalDemoAccountsError(
    response.status === 409 ? "Tên đăng nhập đã tồn tại hoặc yêu cầu đã thay đổi."
      : response.status === 403 ? "Chỉ Admin mới có thể quản lý tài khoản."
        : response.status === 422 ? "Kiểm tra lại thông tin, bao gồm địa chỉ email."
          : "Không thể xử lý yêu cầu tài khoản lúc này.",
    response.status,
  );
}

function requestRow(value: unknown): DemoAccountRequest {
  if (!record(value) || typeof value.id !== "string" || typeof value.login_name !== "string"
    || (value.role !== "CLIENT" && value.role !== "WORKER") || typeof value.display_name !== "string" || typeof value.email !== "string"
    || (value.status !== "PENDING" && value.status !== "CREATED") || typeof value.created_at !== "string"
    || !(value.created_user_id === null || typeof value.created_user_id === "string")) {
    throw new LocalDemoAccountsError("Phản hồi yêu cầu tài khoản không hợp lệ.", 502);
  }
  return value as unknown as DemoAccountRequest;
}

async function publicPost(suffix: "" | "/activate", input: unknown): Promise<Response> {
  if (!config.localDemoAccountsEnabled) throw new LocalDemoAccountsError("Yêu cầu tài khoản chỉ bật trong local demo.", 404);
  let response: Response;
  try {
    response = await fetch(`${config.apiBaseUrl}/api/test-profile/account-requests${suffix}`, {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
  } catch {
    throw new LocalDemoAccountsError("Không kết nối được API local.", 0);
  }
  return response;
}

async function publicRequest(input: Pick<DemoAccountRequest, "login_name" | "role" | "display_name" | "email">): Promise<{ id: string }> {
  const response = await publicPost("", input);
  if (!response.ok) throw safeError(response);
  const raw = await payload(response);
  if (!record(raw) || typeof raw.id !== "string") {
    throw new LocalDemoAccountsError("Phản hồi yêu cầu tài khoản không hợp lệ.", 502);
  }
  return { id: raw.id };
}

export async function activateLocalDemoAccount(input: { user_id: string; token: string; password: string }): Promise<void> {
  const response = await publicPost("/activate", input);
  if (response.status === 410) throw new LocalDemoAccountsError("Liên kết đã hết hạn hoặc đã được sử dụng.", 410);
  if (response.status === 422) throw new LocalDemoAccountsError("Liên kết hoặc mật khẩu không hợp lệ.", 422);
  if (!response.ok) throw safeError(response);
}
export function createLocalDemoAccountsApi(session: SessionStore) {
  const send = createAuthorizedFetch(session);
  return {
    request: publicRequest,
    async list(): Promise<DemoAccountRequest[]> {
      const response = await send("/api/test-profile/account-requests", { headers: { Accept: "application/json" } });
      if (!response.ok) throw safeError(response);
      const raw = await payload(response);
      if (!Array.isArray(raw)) throw new LocalDemoAccountsError("Danh sách yêu cầu tài khoản không hợp lệ.", 502);
      return raw.map(requestRow);
    },
    async approve(requestId: string): Promise<DemoAccountRequest> {
      const response = await send(`/api/test-profile/account-requests/${requestId}/approve`, { method: "POST" });
      if (!response.ok) throw safeError(response);
      return requestRow(await payload(response));
    },
    async approvalMail(requestId: string): Promise<LocalApprovalMail> {
      const response = await send(`/api/test-profile/account-requests/${requestId}/email`);
      if (!response.ok) throw safeError(response);
      const mail = await payload(response);
      if (!record(mail) || typeof mail.recipient !== "string" || typeof mail.subject !== "string"
        || typeof mail.body !== "string" || typeof mail.activation_url !== "string"
        || !mail.activation_url.startsWith("http://127.0.0.1:25174/#/activate-account?")) {
        throw new LocalDemoAccountsError("Email demo không hợp lệ.", 502);
      }
      return { recipient: mail.recipient, subject: mail.subject, body: mail.body, activation_url: mail.activation_url };
    },    async create(input: DemoAccountInput): Promise<{ user_id: string; login_name: string; role: DemoAccountRole }> {
      const response = await send("/api/test-profile/account-requests/create", {
        method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(input),
      });
      if (!response.ok) throw safeError(response);
      const raw = await payload(response);
      if (!record(raw) || typeof raw.user_id !== "string" || typeof raw.login_name !== "string"
        || (raw.role !== "CLIENT" && raw.role !== "WORKER" && raw.role !== "ADMIN")) {
        throw new LocalDemoAccountsError("Phản hồi tạo tài khoản không hợp lệ.", 502);
      }
      return raw as { user_id: string; login_name: string; role: DemoAccountRole };
    },
  };
}

export { publicRequest as requestLocalDemoAccount };

export type LocalDemoAccountsApi = ReturnType<typeof createLocalDemoAccountsApi>;
