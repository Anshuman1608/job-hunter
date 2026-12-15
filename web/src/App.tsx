import { useEffect, useState } from "react";
import Overview from "./pages/Overview";
import Jobs from "./pages/Jobs";
import Applications from "./pages/Applications";
import Setup from "./pages/Setup";
import { Notice } from "./ui";

const PAGES = [
  { id: "overview", label: "Overview" },
  { id: "jobs", label: "Jobs" },
  { id: "applications", label: "Applications" },
  { id: "setup", label: "Setup" },
] as const;
type PageId = (typeof PAGES)[number]["id"];

export default function App() {
  const [page, setPage] = useState<PageId>(() => (localStorage.getItem("job-hunter-page") as PageId) || "overview");
  useEffect(() => localStorage.setItem("job-hunter-page", page), [page]);
  const hasKey = Boolean(sessionStorage.getItem("job-hunter-key"));

  return (
    <div className="app">
      <header className="top">
        <div className="brand">Job Hunter</div>
        <nav aria-label="Pages">
          {PAGES.map((p) => (
            <button key={p.id} className={page === p.id ? "tab active" : "tab"} onClick={() => setPage(p.id)}>
              {p.label}
            </button>
          ))}
        </nav>
      </header>
      <main>
        {!hasKey && (
          <Notice kind="error">
            This page needs the address that <code>scripts/web.py</code> printed when it started (it ends in
            <code>#key=…</code>). Open that address instead.
          </Notice>
        )}
        {page === "overview" && <Overview go={(p) => setPage(p as PageId)} />}
        {page === "jobs" && <Jobs />}
        {page === "applications" && <Applications />}
        {page === "setup" && <Setup />}
      </main>
      <footer className="foot">
        Runs on this computer only. Nothing here submits an application: approved jobs are applied to from Claude
        Code, which asks you before every submission.
      </footer>
    </div>
  );
}
