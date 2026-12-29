import { useEffect, useId, useRef } from "react";
import type { HTMLAttributes, KeyboardEvent, ReactNode } from "react";

import { Icon } from "./icons";
import type { IconName } from "./icons";
import "./components.css";

export type StatusTone = "neutral" | "success" | "pending" | "error" | "info";

export function StatusPill({
  tone = "neutral",
  children,
  dot = false,
  className = "",
}: {
  tone?: StatusTone;
  children: ReactNode;
  dot?: boolean;
  className?: string;
}) {
  return (
    <span className={"fx-status fx-status--" + tone + (className ? " " + className : "")}>
      {dot && <span className="fx-status-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

export function Surface({
  children,
  className = "",
  ...props
}: HTMLAttributes<HTMLElement> & { children: ReactNode }) {
  return <section className={"fx-surface" + (className ? " " + className : "")} {...props}>{children}</section>;
}

/** The last crumb is the current page; earlier ones are plain context, not links. */
export function Breadcrumbs({ items }: { items: string[] }) {
  return (
    <p className="fx-crumbs">
      <Icon name="home" />
      {items.map((item, index) => (
        <span key={item} className={index === items.length - 1 ? "is-current" : undefined}>{item}</span>
      ))}
    </p>
  );
}

export function PageIntro({
  crumbs,
  icon,
  title,
  titleId,
  description,
  actions,
}: {
  crumbs?: string[];
  icon?: IconName;
  title: string;
  titleId?: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <header className="fx-page-intro">
      {crumbs && <Breadcrumbs items={crumbs} />}
      <div className="fx-page-heading">
        {icon && <Icon name={icon} className="fx-page-icon" />}
        <div>
          <h1 id={titleId}>{title}</h1>
          {description && <p className="fx-page-description">{description}</p>}
        </div>
        {actions && <div className="fx-page-actions">{actions}</div>}
      </div>
    </header>
  );
}

export function SectionHeading({ icon, title, children, id }: { icon: IconName; title: string; children?: ReactNode; id?: string }) {
  return (
    <header className="fx-section-heading">
      <h2 id={id}><Icon name={icon} />{title}</h2>
      {children}
    </header>
  );
}

/** Static guidance. Live errors keep their own role="alert" containers. */
export function Notice({ tone = "info", title, children }: { tone?: "info" | "brand" | "error"; title?: string; children?: ReactNode }) {
  return (
    <div className={"fx-notice fx-notice--" + tone}>
      <Icon name={tone === "error" ? "warning" : "info"} />
      <div>{title && <strong>{title}</strong>}{children && <p>{children}</p>}</div>
    </div>
  );
}

export function StatCard({ icon, label, value, tone = "brand", testId, onClick, selected, href }: {
  icon: IconName; label: string; value: ReactNode; tone?: "brand" | "success" | "pending" | "error" | "info" | "neutral"; testId?: string;
  onClick?: () => void; selected?: boolean; href?: string;
}) {
  const content = <>
    <span className={"fx-stat-icon fx-stat-icon--" + tone}><Icon name={icon} /></span>
    <div><span>{label}</span><strong>{value}</strong></div>
  </>;
  if (href) return <a className="fx-stat fx-stat--interactive" href={href} data-testid={testId}>{content}</a>;
  if (onClick) {
    return (
      <button
        type="button"
        className={"fx-stat fx-stat--interactive" + (selected ? " is-selected" : "")}
        data-testid={testId}
        aria-expanded={selected === true}
        aria-controls={selected ? "admin-metric-detail" : undefined}
        onClick={onClick}
      >
        {content}
      </button>
    );
  }
  return (
    <div className="fx-stat" data-testid={testId}>
      {content}
    </div>
  );
}

export function EmptyState({ icon = "inbox", title, children }: { icon?: IconName; title: string; children?: ReactNode }) {
  return (
    <div className="fx-empty">
      <Icon name={icon} />
      <p className="fx-empty-title">{title}</p>
      {children}
    </div>
  );
}

/** Asks before an action is sent. It never reports a result: the caller shows what the API answered. */
export function ConfirmDialog({ title, children, confirmLabel, onConfirm, onClose }: {
  title: string; children: ReactNode; confirmLabel: string; onConfirm: () => void; onClose: () => void;
}) {
  const id = useId();
  const panel = useRef<HTMLDivElement | null>(null);
  const back = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const opener = document.activeElement;
    back.current?.focus();
    return () => { if (opener instanceof HTMLElement && opener.isConnected) opener.focus(); };
  }, []);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const buttons = panel.current?.querySelectorAll("button");
    if (!buttons?.length) return;
    const edge = event.shiftKey ? buttons[0] : buttons[buttons.length - 1];
    if (document.activeElement === edge) {
      event.preventDefault();
      (event.shiftKey ? buttons[buttons.length - 1] : buttons[0]).focus();
    }
  }

  return (
    <div className="fx-dialog-backdrop" onKeyDown={onKeyDown}>
      <div className="fx-dialog" role="dialog" aria-modal="true" aria-labelledby={id} ref={panel}>
        <h2 id={id}>{title}</h2>
        {children}
        <div className="fx-dialog-actions">
          <button type="button" className="fx-button" ref={back} onClick={onClose}>Quay lại</button>
          <button type="button" className="fx-button fx-button--primary" onClick={onConfirm}>{confirmLabel}</button>
        </div>
      </div>
    </div>
  );
}
