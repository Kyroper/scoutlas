import React from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/barlow/400.css";
import "@fontsource/barlow/500.css";
import "@fontsource/barlow/600.css";
import "@fontsource/barlow-condensed/500.css";
import "@fontsource/barlow-condensed/600.css";
import "@fontsource/barlow-condensed/700.css";
import "@fontsource/barlow-condensed/800.css";
import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import "flag-icons/css/flag-icons.min.css";
import App from "./App";
import "./styles.css";
import "./myteam.css";
import "./overview.css";
import "./backdrop.css";

// Every /api call carries the per-launch session token the local server embedded in index.html.
// Other web pages cannot read it, so they cannot drive the local API.
const sessionToken = document.querySelector('meta[name="scoutlas-session"]')?.content || "";
if (sessionToken) {
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const url = typeof input === "string" ? input : input?.url || "";
    if (!url.startsWith("/api/")) return nativeFetch(input, init);
    const headers = new Headers(init.headers || (typeof input === "string" ? undefined : input.headers));
    headers.set("X-Scoutlas-Token", sessionToken);
    return nativeFetch(input, { ...init, headers });
  };
}

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
