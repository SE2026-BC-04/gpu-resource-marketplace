import type { SessionStore, SignedOutReason } from "../../api/session";
import { LoginForm } from "../auth/LoginForm";
import { StatusPill } from "../design-system/components";
import type { MouseEvent, ReactNode } from "react";
import "./landing.css";

function FoxismBrand() {
  return (
    <a className="fx-brand" href="#/" aria-label="Foxism home">
      <span className="fx-brand-mark" aria-hidden="true">F</span>
      <span className="fx-brand-copy"><strong>Foxism</strong><small>GPU MARKETPLACE</small></span>
    </a>
  );
}

function focusLandingTarget(event: MouseEvent<HTMLAnchorElement>, id: string) {
  event.preventDefault();
  document.getElementById(id)?.focus();
}

export function LandingPage({ session, reason }: { session: SessionStore; reason?: SignedOutReason }) {
  return (
    <main className="fx-landing">
      <a className="fx-landing-skip" href="#landing-content" onClick={(event) => focusLandingTarget(event, "landing-content")}>
        Skip to sign in
      </a>
      <header className="fx-landing-top">
        <FoxismBrand />
        <nav className="fx-public-navigation" aria-label="Public navigation">
          <a className="fx-public-link" href="#/explorer">Public Explorer</a>
        </nav>
        <StatusPill className="status" tone="success" dot>Development preview</StatusPill>
      </header>

      <div id="landing-content" className="fx-landing-grid" tabIndex={-1}>
        <section className="fx-landing-story" aria-labelledby="welcome-title">
          <p className="fx-eyebrow">A shared computing workspace</p>
          <h1 id="welcome-title">GPU Resource Marketplace</h1>
          <p className="fx-landing-lede">
            Discover available GPU capacity, manage Listings and follow your Jobs from one workspace.
          </p>
          <div className="fx-landing-capabilities" aria-label="Workspace areas">
            <div><span className="fx-capability-icon" aria-hidden="true">01</span><span><strong>Discover capacity</strong><small>Browse GPU Listings</small></span></div>
            <div><span className="fx-capability-icon" aria-hidden="true">02</span><span><strong>Manage resources</strong><small>Keep your Listings in view</small></span></div>
            <div><span className="fx-capability-icon" aria-hidden="true">03</span><span><strong>Follow your work</strong><small>Track Job activity</small></span></div>
          </div>
        </section>

        <section className="fx-login-panel" aria-label="Sign in to the marketplace">
          <div className="fx-login-panel-heading">
            <p className="fx-eyebrow">Welcome back</p>
            <p>Sign in to continue to your workspace.</p>
          </div>
          <LoginForm store={session} reason={reason} />
          <p className="fx-login-footnote">Use the account provided for your development environment.</p>
        </section>
      </div>

      <footer className="fx-landing-footer">
        <span>GPU Resource Marketplace</span>
        <span>Workspace preview</span>
      </footer>
    </main>
  );
}

export function PublicExplorerPage({ children }: { children: ReactNode }) {
  return (
    <main className="fx-landing fx-public-explorer">
      <a className="fx-landing-skip" href="#public-explorer-content" onClick={(event) => focusLandingTarget(event, "public-explorer-content")}>
        Skip to content
      </a>
      <header className="fx-landing-top">
        <FoxismBrand />
        <nav className="fx-public-navigation" aria-label="Public navigation">
          <a className="fx-public-link" href="#/">Back to landing</a>
        </nav>
      </header>
      <div id="public-explorer-content" className="fx-public-explorer-content" tabIndex={-1}>
        {children}
      </div>
      <footer className="fx-landing-footer">
        <span>GPU Resource Marketplace</span>
        <span>Public network preview</span>
      </footer>
    </main>
  );
}

