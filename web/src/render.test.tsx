// Renders the app against a fake server, so a page that breaks on real data fails here.
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const job = {
  job_id: 7, company: "Acme Analytics", title: "Senior Data Engineer", location: "Bengaluru", location_tier: 1, remote: 0,
  source: "naukri", url: "https://www.naukri.com/job-listings-senior-data-engineer-acme-121224001234", posted_date: "2026-12-12",
  salary: null, pre_score: 74, match_score: 82, match_notes: "Strong Spark match", eligibility: "eligible",
  eligibility_reason: null, decision: "review", skip_reason: null, first_seen: "2026-12-13T09:00:00", closed_at: null,
  changed_since_scored: 0,
};

const answers: Record<string, unknown> = {
  "/api/overview": {
    setup: { ready: false, next: "", steps: [{ step: "resume read", done: true, how: "" }, { step: "profile written", done: false, how: "" }] },
    stats: { total_applied: 3, awaiting_reply: 2, responded: 1, response_rate_pct: 33, interviewed: 1, offers: 0, jobs_seen: 40, by_status: {} },
    due: {
      upcoming_interviews: [{ company: "Beta", title: "Data Engineer", scheduled_at: "2026-12-18T15:00:00", round: "Technical" }],
      next_actions: [], followups_due: [{ app_id: 2, company: "Gamma", title: "ETL Developer", days_idle: 9 }], ghost_candidates: [],
    },
    jobs: { by_decision: { review: 4, approved: 2 }, unscored: 1 },
    sites: { linkedin: "assisted", naukri: "approve" },
    name: "Priya Sharma",
    limits: { min_match_score: 70, max_applications_per_run: 10 },
  },
  "/api/jobs": [job],
  "/api/applications": [],
  "/api/site-plan": { sites: [{ site: "naukri", label: "Naukri", mode: "approve", pages: [{ query: "Senior Data Engineer", place: "Bengaluru", url: "https://www.naukri.com/x" }] }] },
  "/api/settings": {
    preferences_saved: false, preferences: {}, profile: {}, search: { site_queries: [], titles: {}, keywords: [] },
    sites: {
      linkedin: { label: "LinkedIn", note: "LinkedIn's terms restrict automation.", default_mode: "assisted", countries: [], mode: null },
      naukri: { label: "Naukri", note: "Naukri's terms restrict automation.", default_mode: "approve", countries: ["india"], mode: null },
    },
    modes: ["assisted", "approve", "off"], resume: {}, validation: null,
  },
};

let container: HTMLDivElement;
const posts: { path: string; body: unknown }[] = [];

beforeEach(() => {
  sessionStorage.setItem("job-hunter-key", "k");
  localStorage.clear();
  posts.length = 0;
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => {
    const bare = path.split("?")[0];
    if (init?.method === "POST") {
      posts.push({ path: bare, body: JSON.parse(String(init.body)) });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
    return new Response(JSON.stringify(answers[bare] ?? { error: "missing" }), { status: bare in answers ? 200 : 404 });
  }));
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  vi.unstubAllGlobals();
  container.remove();
});

async function render() {
  const root = createRoot(container);
  await act(async () => root.render(<App />));
  await act(async () => new Promise((r) => setTimeout(r, 0)));
  return root;
}

async function click(el: Element | null | undefined) {
  if (!el) throw new Error("element not found");
  await act(async () => (el as HTMLElement).click());
  await act(async () => new Promise((r) => setTimeout(r, 0)));
}

const button = (label: string) => Array.from(container.querySelectorAll("button")).find((b) => b.textContent?.trim() === label);

describe("App", () => {
  it("shows the overview with what needs the user", async () => {
    await render();
    expect(container.textContent).toContain("Hello, Priya");
    expect(container.textContent).toContain("Interview: Beta, Data Engineer");
    expect(container.textContent).toContain("/job-hunt apply approved");
    expect(container.textContent).toContain("LinkedIn and Naukri");
  });

  it("approves a job from the jobs list", async () => {
    await render();
    await click(button("Jobs"));
    expect(container.textContent).toContain("Senior Data Engineer");
    await click(button("Approve"));
    expect(posts).toEqual([{ path: "/api/jobs/7/decision", body: { decision: "approved" } }]);
  });

  it("defaults Naukri by country on the setup page", async () => {
    await render();
    await click(button("Setup"));
    const selects = () => Array.from(container.querySelectorAll("select")).filter((s) => s.querySelector('option[value="approve"]'));
    expect(selects().map((s) => s.value)).toEqual(["assisted", "off"]);
    const country = container.querySelector('input[placeholder="India"]') as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(country, "India");
      country.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(selects().map((s) => s.value)).toEqual(["assisted", "approve"]);
    expect(container.textContent).toContain("Naukri's terms restrict automation.");
  });
});
