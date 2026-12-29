import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { createAuthApi } from "./api/auth";
import { createSessionStore } from "./api/session";
import { config } from "./config";
import { App } from "./ui/App";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("Root element was not found");

// Only the disposable local demo restores a tab-scoped 15-minute session across reloads.
const session = createSessionStore(createAuthApi(), undefined, { persistLocalDemo: config.localDemoAccountsEnabled });

createRoot(root).render(
  <StrictMode>
    <App session={session} />
  </StrictMode>,
);
