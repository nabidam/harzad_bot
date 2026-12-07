import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./app";
import { RadioJavanPage } from "./rj/radiojavan-page";
import { bootTg } from "./theme";
import "./styles.css";

// Theme + SDK boot before first paint (v1 called bootTg() on load).
bootTg();

// Two entry pages share one build: the main Mini App at / and the
// RadioJavan catalog at /radiojavan. In-page navigation inside RJ is client
// state only, so this decision runs once per document load.
const path = window.location.pathname.replace(/\/+$/, "") || "/";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {path === "/radiojavan" ? <RadioJavanPage /> : <App />}
  </StrictMode>,
);
