/**
 * App entry: the header and a tiny hash router (no routing library needed).
 *
 * Routes:  #/  library  ·  #/doc/:id  one document  ·  #/diff/:id  a revision diff  ·  #/bom  BOM search
 * A route may carry a query, e.g. #/doc/5?bom=12 opens document 5 with BOM row 12 selected.
 *
 * The header shows whether the optional AI fallback is configured (from /api/health) and a "your name" field;
 * that name is stored in localStorage and recorded on every correction in the audit trail.
 * On the public demo (health.demo) a dismissible banner explains the demo's limits.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";

import { api, getUser, setUser } from "./api.js";
import BomSearch from "./components/BomSearch.jsx";
import DiffView from "./components/DiffView.jsx";
import DocumentView from "./components/DocumentView.jsx";
import Library from "./components/Library.jsx";
import "./styles.css";

function parseHash() {
  const raw = window.location.hash.replace(/^#/, "") || "/";
  const [path, query = ""] = raw.split("?");
  return { parts: path.split("/").filter(Boolean), query: new URLSearchParams(query) };
}

function useRoute() {
  const [route, setRoute] = useState(parseHash);
  useEffect(() => {
    const onChange = () => setRoute(parseHash());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

function AiPill({ health }) {
  if (!health) return null;
  if (!health.ok) return <span className="pill pill-bad">API offline</span>;
  const ai = health.ai || {};
  if (ai.enabled && ai.cache_only) {
    return (
      <span className="pill pill-good" title="Answers recorded from a real LLM call are replayed from a cache; nothing is sent">
        AI: {ai.provider} · cached replay
      </span>
    );
  }
  return ai.enabled ? (
    <span className="pill pill-good" title="Missing / low-confidence fields are sent to the LLM as crops">
      AI: {ai.provider}
      {ai.model ? ` · ${ai.model}` : ""}
    </span>
  ) : (
    <span className="pill" title="No LLM configured: low-confidence fields are marked 'needs review'">
      AI: off
    </span>
  );
}

const BANNER_KEY = "drawing-analyzer.demo-banner-closed";

function DemoBanner() {
  const [closed, setClosed] = useState(() => sessionStorage.getItem(BANNER_KEY) === "1");
  if (closed) return null;
  return (
    <div className="demo-banner" role="status">
      <span>Public demo: data resets when the server sleeps. First load may take ~1 minute.</span>
      <button
        className="icon"
        aria-label="Dismiss"
        onClick={() => {
          sessionStorage.setItem(BANNER_KEY, "1");
          setClosed(true);
        }}
      >
        ✕
      </button>
    </div>
  );
}

function UserField() {
  const [name, setName] = useState(getUser);
  return (
    <label className="user-field" title="Recorded in the audit trail for every correction you make">
      <span>Your name</span>
      <input
        value={name}
        placeholder="anonymous"
        onChange={(e) => {
          setName(e.target.value);
          setUser(e.target.value);
        }}
      />
    </label>
  );
}

function App() {
  const { parts, query } = useRoute();
  const [section, id] = parts;
  const [health, setHealth] = useState(null);
  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth({ ok: false }));
  }, []);
  let page;
  if (section === "doc" && id) page = <DocumentView key={id} docId={Number(id)} query={query} />;
  else if (section === "diff" && id) page = <DiffView key={id} diffId={Number(id)} />;
  else if (section === "bom") page = <BomSearch />;
  else page = <Library />;

  const nav = (href, label, active) => (
    <a href={href} className={active ? "nav-link active" : "nav-link"}>
      {label}
    </a>
  );
  return (
    <div className="app">
      <header className="app-header">
        <a href="#/" className="brand">
          Drawing Analyzer
        </a>
        <nav>
          {nav("#/", "Library", !section || section === "doc" || section === "diff")}
          {nav("#/bom", "BOM search", section === "bom")}
        </nav>
        <div className="header-right">
          <AiPill health={health} />
          <UserField />
        </div>
      </header>
      {health && health.demo && <DemoBanner />}
      <main className="app-main">{page}</main>
    </div>
  );
}

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
