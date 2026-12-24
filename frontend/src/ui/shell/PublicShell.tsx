import type { ReactNode } from "react";

import { Icon } from "../design-system/icons";
import type { IconName } from "../design-system/icons";
import { FoxismBrand } from "./AppShell";
import type { PublicView } from "./routes";

const links: { view: PublicView; label: string; icon: IconName }[] = [
  { view: "home", label: "Trang chủ", icon: "home" },
  { view: "explorer", label: "Explorer", icon: "layers" },
  { view: "login", label: "Đăng nhập", icon: "user" },
];

/** Frame of every signed-out page. The one navigation is a sidebar on wide screens and a tab bar on phones. */
export function PublicShell({ view, children }: { view: PublicView; children: ReactNode }) {
  return (
    <div className="fx-app-shell fx-public-shell">
      <a
        className="fx-skip-link"
        href="#public-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("public-content")?.focus();
        }}
      >
        Tới nội dung chính
      </a>
      <aside className="fx-sidebar">
        <FoxismBrand href="#/home" label="Trang chủ Foxism" />
        <nav className="fx-nav fx-public-nav" aria-label="Điều hướng công khai">
          {links.map((link) => (
            <a
              key={link.view}
              className={"fx-nav-link" + (view === link.view ? " is-active" : "")}
              href={"#/" + link.view}
              aria-current={view === link.view ? "page" : undefined}
            >
              <Icon name={link.icon} />{link.label}
            </a>
          ))}
        </nav>
      </aside>
      <div className="fx-main-column">
        <main id="public-content" className="fx-main-content" tabIndex={-1}>{children}</main>
      </div>
    </div>
  );
}
