import type { HTMLAttributes, ReactNode } from "react";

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

export function PageIntro({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <header className="fx-page-intro">
      <div>
        {eyebrow && <p className="fx-eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {description && <p className="fx-page-description">{description}</p>}
      </div>
      {actions && <div className="fx-page-actions">{actions}</div>}
    </header>
  );
}

