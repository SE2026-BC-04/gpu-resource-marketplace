import { PageIntro, SectionHeading, StatusPill, Surface } from "../design-system/components";
import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import "./explorer.css";

export type ExplorerViewState = "loading" | "unavailable" | "error" | "empty";

const stateCopy: Record<ExplorerViewState, {
  label: string;
  title: string;
  description: string;
  tone: "pending" | "error" | "info";
  icon: IconName;
}> = {
  loading: {
    label: "Đang tải",
    title: "Đang tải dữ liệu mạng đã xác minh",
    description: "Đang lấy dữ liệu Explorer từ dịch vụ đọc mạng đã được duyệt.",
    tone: "pending",
    icon: "refresh",
  },
  unavailable: {
    label: "Chờ cấu hình nguồn dữ liệu",
    title: "Mạng chưa được cấu hình",
    description: "Chưa có dữ liệu chuỗi, ví, token hay giao dịch nào trong bản này.",
    tone: "pending",
    icon: "server",
  },
  error: {
    label: "Không tải được",
    title: "Không tải được dữ liệu Explorer",
    description: "Dịch vụ đọc mạng không trả về dữ liệu. Hãy thử lại sau.",
    tone: "error",
    icon: "warning",
  },
  empty: {
    label: "Chưa có hoạt động",
    title: "Chưa có hoạt động được lập chỉ mục",
    description: "Dịch vụ đọc mạng đã được duyệt không trả về hoạt động nào cho trang này.",
    tone: "info",
    icon: "inbox",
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
      <div className="fx-explorer-state__symbol" aria-hidden="true"><Icon name={copy.icon} /></div>
      <h2>{copy.title}</h2>
      <p>{copy.description}</p>
      <StatusPill tone={copy.tone}>{copy.label}</StatusPill>
      {state === "unavailable" && (
        <p className="fx-explorer-state__note">
          Trang này để trống cho tới khi dịch vụ đọc mạng đã duyệt và manifest sẵn sàng.
        </p>
      )}
      {isError && onRetry && <button className="fx-button" type="button" onClick={onRetry}><Icon name="refresh" />Thử lại</button>}
    </Surface>
  );
}

export function ExplorerPage() {
  return (
    <>
      <PageIntro
        crumbs={["Explorer"]}
        title="Explorer công khai"
        description="Hoạt động mạng đã xác minh sẽ hiển thị tại đây khi có dịch vụ đọc mạng được duyệt."
      />
      <div className="fx-explorer">
        <ExplorerStatePanel state="unavailable" />
        <Surface className="fx-explorer-legend" aria-label="Chú giải trạng thái">
          <SectionHeading icon="layers" title="Chú giải, không phải dữ liệu mạng" />
          <dl>
            <dt><StatusPill tone="pending"><Icon name="clock" />Pending</StatusPill></dt>
            <dd>Đang chờ xác nhận, chưa hoàn tất.</dd>
            <dt><StatusPill tone="success"><Icon name="check" />Finalized</StatusPill></dt>
            <dd>Đã được xác nhận cuối cùng.</dd>
          </dl>
          <p className="fx-hint">Đây chỉ là ý nghĩa trạng thái. Khi chưa có nguồn dữ liệu, Explorer không hiển thị giao dịch nào.</p>
        </Surface>
      </div>
    </>
  );
}
