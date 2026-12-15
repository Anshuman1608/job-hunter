// Talks to scripts/web.py. Every call carries the key that web.py printed at start; the browser
// receives it in the address (#key=...) and keeps it for this tab only.

const KEY_STORE = "job-hunter-key";

export function takeKeyFromAddress(): string {
  const match = window.location.hash.match(/key=([A-Za-z0-9_-]+)/);
  if (match) {
    sessionStorage.setItem(KEY_STORE, match[1]);
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  return sessionStorage.getItem(KEY_STORE) || "";
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function call<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: {
      "X-Job-Hunter-Key": sessionStorage.getItem(KEY_STORE) || "",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    // an empty or non-JSON answer is reported below
  }
  if (!res.ok) {
    const message = (data as { error?: string } | null)?.error || `Request failed (${res.status})`;
    throw new ApiError(message, res.status);
  }
  return data as T;
}

export const get = <T>(path: string) => call<T>("GET", path);
export const post = <T>(path: string, body: unknown) => call<T>("POST", path, body);

export function query(params: Record<string, string | number | undefined | null>): string {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null && v !== "")
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

// ---------------------------------------------------------------- shapes

export type Decision = "new" | "review" | "shortlisted" | "approved" | "skipped" | "applied";

export interface Job {
  job_id: number;
  company: string;
  title: string;
  location: string | null;
  location_tier: number | null;
  remote: number;
  source: string | null;
  url: string | null;
  posted_date: string | null;
  salary: string | null;
  pre_score: number | null;
  match_score: number | null;
  match_notes: string | null;
  eligibility: string;
  eligibility_reason: string | null;
  decision: Decision;
  skip_reason: string | null;
  first_seen: string;
  closed_at: string | null;
  changed_since_scored: number;
}

export interface JobDetail extends Job {
  id: number;
  description: string | null;
  application: { app_id: number; status: string; applied_at: string } | null;
}

export interface Application {
  app_id: number;
  job_id: number;
  company: string;
  title: string;
  location: string | null;
  url: string | null;
  source: string | null;
  status: string;
  applied_at: string;
  status_updated_at: string;
  method: string | null;
  next_action: string | null;
  next_action_due: string | null;
  notes: string | null;
}

export interface ApplicationDetail extends Application {
  history: { old_status: string | null; new_status: string; changed_at: string; reason: string | null }[];
  emails: { email_id: number; sender: string; subject: string; received_at: string; category: string; summary: string }[];
  interviews: { interview_id: number; round: string; scheduled_at: string; mode: string; link: string; outcome: string }[];
}

export interface SetupStep {
  step: string;
  done: boolean;
  how: string;
}

export interface Overview {
  setup: { ready: boolean; steps: SetupStep[]; next: string };
  stats: {
    total_applied: number;
    awaiting_reply: number;
    responded: number;
    response_rate_pct: number;
    interviewed: number;
    offers: number;
    jobs_seen: number;
    by_status: Record<string, number>;
  };
  due: {
    upcoming_interviews: { company: string; title: string; scheduled_at: string; round: string | null }[];
    next_actions: { app_id: number; company: string; title: string; next_action: string; next_action_due: string; overdue: boolean }[];
    followups_due: { app_id: number; company: string; title: string; days_idle: number }[];
    ghost_candidates: { app_id: number; company: string; title: string; days_idle: number }[];
  };
  jobs: { by_decision: Record<string, number>; unscored: number };
  sites: Record<string, string>;
  name: string;
  limits: { min_match_score: number | null; max_applications_per_run: number | null };
}

export interface SiteInfo {
  label: string;
  note: string;
  default_mode: string;
  countries: string[];
  mode: string | null;
}

export interface Settings {
  preferences_saved: boolean;
  preferences: Record<string, unknown>;
  profile: Record<string, unknown>;
  search: { site_queries: string[]; titles: Record<string, unknown>; keywords: string[] };
  sites: Record<string, SiteInfo>;
  modes: string[];
  resume: Record<string, unknown>;
  validation: { ok: boolean; errors: { file: string; key: string; problem: string }[] } | null;
}

export interface SitePlan {
  sites: { site: string; label: string; mode: string; pages: { query: string; place: string; url: string }[] }[];
  note?: string;
}

export const STATUSES = [
  "applied", "acknowledged", "assessment", "interview", "offer", "accepted",
  "rejected", "withdrawn", "ghosted", "apply_failed",
];
