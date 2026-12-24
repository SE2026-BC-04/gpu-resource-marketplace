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
    expect(screen.getByRole("heading", { name: "Đang tải dữ liệu mạng đã xác minh" })).toBeInTheDocument();
  });

  it("shows an unavailable setup state without claiming network data", () => {
    render(<ExplorerStatePanel state="unavailable" />);

    expect(screen.getByRole("heading", { name: "Mạng chưa được cấu hình" })).toBeInTheDocument();
    expect(screen.getByText("Trang này để trống cho tới khi dịch vụ đọc mạng đã duyệt và manifest sẵn sàng.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("announces an error and invokes an accessible retry action", () => {
    const onRetry = vi.fn();
    render(<ExplorerStatePanel state="error" onRetry={onRetry} />);

    expect(screen.getByRole("alert")).toHaveAttribute("aria-live", "assertive");
    fireEvent.click(screen.getByRole("button", { name: "Thử lại" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("distinguishes a valid empty result from unavailable data", () => {
    render(<ExplorerStatePanel state="empty" />);

    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "false");
    expect(screen.getByRole("heading", { name: "Chưa có hoạt động được lập chỉ mục" })).toBeInTheDocument();
  });

  it("keeps the decorative symbol out of the accessibility tree", () => {
    const { container } = render(<ExplorerStatePanel state="empty" />);

    expect(container.querySelector(".fx-explorer-state__symbol")).toHaveAttribute("aria-hidden", "true");
  });
});
