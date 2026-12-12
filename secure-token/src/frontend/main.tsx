import React from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ProviderPortal } from "./provider/ProviderPortal";
import "./styles.css";

// The provider portal is a separate audience (child 16): own sign-in, own session cookie.
const isProviderPortal = window.location.pathname.startsWith("/provider");

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {isProviderPortal ? <ProviderPortal /> : <App />}
  </React.StrictMode>,
);
