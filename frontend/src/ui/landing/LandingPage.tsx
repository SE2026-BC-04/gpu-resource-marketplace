import type { SessionStore, SignedOutReason } from "../../api/session";
import { LoginForm } from "../auth/LoginForm";
import { StatusPill } from "../design-system/components";
import "./landing.css";

export function LandingPage({ session, reason }: { session: SessionStore; reason?: SignedOutReason }) {
  return (
    <main className="fx-landing">
      <header className="fx-landing-top">
        <a className="fx-brand" href="#/" aria-label="Foxism home">
          <span className="fx-brand-mark" aria-hidden="true">F</span>
          <span className="fx-brand-copy"><strong>Foxism</strong><small>GPU MARKETPLACE</small></span>
        </a>
        <StatusPill className="status" tone="success" dot>Development preview</StatusPill>
      </header>

      <div className="fx-landing-grid">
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

