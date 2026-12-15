import { FormEvent, useEffect, useState } from "react";
import { fileToBase64, get, post, Settings, SiteInfo, SitePlan } from "../api";
import { Command, Notice, safeLink, useLoad } from "../ui";

type Prefs = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const MODE_TEXT: Record<string, string> = {
  assisted: "Claude finds and fills; you press the final submit yourself",
  approve: "Claude submits after you say yes to each application",
  off: "Not used",
};

export default function Setup() {
  const { data, error, reload } = useLoad(() => get<Settings>("/api/settings"));
  if (error) return <Notice kind="error">{error}</Notice>;
  if (!data) return <p className="muted">Loading…</p>;
  return (
    <section>
      <h1>Setup</h1>
      <p className="muted">
        Three steps: your resume, your preferences, then Claude builds your profile and search from the resume. Everything
        stays in this folder on your computer.
      </p>
      <ResumeStep settings={data} done={reload} />
      <PreferencesStep settings={data} done={reload} />
      <ProfileStep settings={data} />
      <SitesStep settings={data} done={reload} />
    </section>
  );
}

function ResumeStep({ settings, done }: { settings: Settings; done: () => void }) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ kind: "ok" | "error" | "warn"; text: string } | null>(null);
  const meta = settings.resume as { source?: string; extracted_at?: string; characters?: number };

  async function upload(file: File) {
    setBusy(true);
    setResult(null);
    try {
      const content = await fileToBase64(file);
      const r = await post<{ words: number; warnings: string[] }>("/api/setup/resume", { filename: file.name, content });
      setResult(
        r.warnings.length
          ? { kind: "warn", text: `Read ${r.words} words. ${r.warnings.join(" ")}` }
          : { kind: "ok", text: `Read ${r.words} words from ${file.name}.` },
      );
      done();
    } catch (e) {
      setResult({ kind: "error", text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>1. Your resume</h2>
      {meta?.extracted_at ? (
        <p>
          Using <strong>{(meta.source || "").split(/[\\/]/).pop()}</strong>, read {meta.extracted_at.slice(0, 10)}. Upload a
          new one to replace it.
        </p>
      ) : (
        <p>PDF, Word (.docx) or plain text, up to 8 MB.</p>
      )}
      <input
        type="file"
        accept=".pdf,.docx,.txt,.md"
        disabled={busy}
        aria-label="Resume file"
        onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])}
      />
      {busy && <p className="muted">Reading…</p>}
      {result && <Notice kind={result.kind}>{result.text}</Notice>}
    </div>
  );
}

function tierCities(prefs: Prefs): string {
  const tiers: { label: string; match: string[] }[] = prefs?.locations?.tiers || [];
  return tiers
    .filter((t) => t.label !== "Remote")
    .map((t) => t.label)
    .join(", ");
}

function remoteChoice(prefs: Prefs): string {
  const tiers: { label: string }[] = prefs?.locations?.tiers || [];
  const at = tiers.findIndex((t) => t.label === "Remote");
  if (!tiers.length) return "first";
  return at === -1 ? "no" : at === 0 ? "first" : "last";
}

// A new user gets each site's default, but only where the site serves their country (Naukri: India).
export function defaultMode(site: SiteInfo, country: string): string {
  const c = country.trim().toLowerCase();
  if (site.countries.length && !site.countries.some((n) => n.toLowerCase() === c || (n === "india" && c === "bharat"))) return "off";
  return site.default_mode;
}

export function initialForm(settings: Settings) {
  const p = settings.preferences as Prefs;
  const has = settings.preferences_saved;
  return {
    country: has ? p.home?.country || "" : "",
    cities: has ? tierCities(p) : "",
    remote: has ? remoteChoice(p) : "first",
    currency: p?.salary?.currency || "",
    salary_period: p?.salary?.period || "year",
    current_salary: p?.salary?.current ?? "",
    expected_salary: p?.salary?.expected ?? "",
    notice_days: p?.notice_period_days ?? "",
    min_match_score: p?.min_match_score ?? 70,
    max_applications_per_run: p?.max_applications_per_run ?? 10,
    max_posting_age_days: p?.max_posting_age_days ?? 21,
    company_blocklist: (p?.company_blocklist || []).join(", "),
    company_wishlist: (p?.company_wishlist || []).join(", "),
    discreet: has ? p?.discreet ?? true : true,
    mail: p?.mail?.address || "",
    mail_host: "",
    sites: Object.fromEntries(Object.entries(settings.sites).map(([k, s]) => [k, has ? s.mode || "off" : defaultMode(s, "")])) as Record<string, string>,
  };
}

function PreferencesStep({ settings, done }: { settings: Settings; done: () => void }) {
  const [form, setForm] = useState(() => initialForm(settings));
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const exists = settings.preferences_saved;
  const [sitesTouched, setSitesTouched] = useState(exists);
  useEffect(() => setForm(initialForm(settings)), [settings]);
  const set = (key: string, value: unknown) => setForm((f) => ({ ...f, [key]: value }));
  const siteModes: Record<string, string> = sitesTouched
    ? form.sites
    : Object.fromEntries(Object.entries(settings.sites).map(([k, s]) => [k, defaultMode(s, form.country)]));

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      await post("/api/setup/preferences", { ...form, sites: siteModes });
      setMessage({ kind: "ok", text: "Preferences saved." });
      done();
    } catch (err) {
      setMessage({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={save}>
      <h2>2. Where and how you want to work</h2>
      {exists && <p className="muted">Saving rewrites your preferences file with what is below.</p>}
      <div className="grid">
        <label className="field">
          Country you live and work in
          <input required value={form.country} onChange={(e) => set("country", e.target.value)} placeholder="India" />
        </label>
        <label className="field">
          Cities, in order of preference
          <input value={form.cities} onChange={(e) => set("cities", e.target.value)} placeholder="Bengaluru, Pune" />
        </label>
        <label className="field">
          Remote roles
          <select value={form.remote} onChange={(e) => set("remote", e.target.value)}>
            <option value="first">Prefer remote</option>
            <option value="last">After my cities</option>
            <option value="no">Not interested</option>
          </select>
        </label>
        <label className="field">
          Salary currency
          <input value={form.currency} onChange={(e) => set("currency", e.target.value)} placeholder="INR" maxLength={3} />
        </label>
        <label className="field">
          Paid per
          <select value={form.salary_period} onChange={(e) => set("salary_period", e.target.value)}>
            <option value="year">Year</option>
            <option value="month">Month</option>
            <option value="hour">Hour</option>
          </select>
        </label>
        <label className="field">
          Expected salary
          <input type="number" min={0} value={form.expected_salary} onChange={(e) => set("expected_salary", e.target.value)} />
        </label>
        <label className="field">
          Current salary (optional)
          <input type="number" min={0} value={form.current_salary} onChange={(e) => set("current_salary", e.target.value)} />
        </label>
        <label className="field">
          Notice period in days
          <input type="number" min={0} value={form.notice_days} onChange={(e) => set("notice_days", e.target.value)} />
        </label>
        <label className="field">
          Lowest match score to apply
          <input type="number" min={0} max={100} value={form.min_match_score} onChange={(e) => set("min_match_score", e.target.value)} />
        </label>
        <label className="field">
          Most applications per run
          <input type="number" min={1} max={50} value={form.max_applications_per_run} onChange={(e) => set("max_applications_per_run", e.target.value)} />
        </label>
        <label className="field">
          Ignore postings older than (days)
          <input type="number" min={1} max={90} value={form.max_posting_age_days} onChange={(e) => set("max_posting_age_days", e.target.value)} />
        </label>
        <label className="field">
          Email for replies (optional)
          <input type="email" value={form.mail} onChange={(e) => set("mail", e.target.value)} placeholder="you@example.com" />
        </label>
      </div>
      <label className="field">
        Companies to never apply to
        <input value={form.company_blocklist} onChange={(e) => set("company_blocklist", e.target.value)} placeholder="Your current employer" />
      </label>
      <label className="field">
        Companies you would love to work for
        <input value={form.company_wishlist} onChange={(e) => set("company_wishlist", e.target.value)} />
      </label>
      <label className="check">
        <input type="checkbox" checked={form.discreet} onChange={(e) => set("discreet", e.target.checked)} />
        Keep my search discreet (skip my current employer and its group companies)
      </label>

      <h3>Job sites</h3>
      {Object.entries(settings.sites).map(([name, site]) => (
        <div className="site" key={name}>
          <label className="field">
            {site.label}
            <select
              value={siteModes[name]}
              onChange={(e) => {
                setSitesTouched(true);
                set("sites", { ...siteModes, [name]: e.target.value });
              }}
            >
              {settings.modes.map((m) => (
                <option key={m} value={m}>{MODE_TEXT[m] || m}</option>
              ))}
            </select>
          </label>
          <p className="small muted">{site.note}</p>
        </div>
      ))}
      <button className="btn btn-primary" disabled={busy}>{busy ? "Saving…" : "Save preferences"}</button>
      {message && <Notice kind={message.kind}>{message.text}</Notice>}
    </form>
  );
}

function ProfileStep({ settings }: { settings: Settings }) {
  const profile = settings.profile as { name?: string; current_title?: string; target_roles?: string[] };
  const errors = settings.validation?.errors || [];
  return (
    <div className="card">
      <h2>3. Profile and search, built by Claude</h2>
      {profile?.name ? (
        <p>
          Profile ready for <strong>{profile.name}</strong>
          {profile.current_title ? `, ${profile.current_title}` : ""}.
          {profile.target_roles?.length ? ` Looking for: ${profile.target_roles.join(", ")}.` : ""}
        </p>
      ) : (
        <p>Claude reads your resume, writes your profile (only facts from the resume) and builds the search. Run this in Claude Code:</p>
      )}
      <Command text={profile?.name ? "/job-hunt profile" : "/job-hunt setup"} />
      {settings.search.site_queries.length > 0 && (
        <p className="small muted">Searches on job sites: {settings.search.site_queries.join(", ")}</p>
      )}
      {errors.length > 0 && (
        <Notice kind="warn">
          Something in your settings needs fixing:
          <ul>{errors.map((e) => <li key={`${e.file}${e.key}`}>{e.file} {e.key}: {e.problem}</li>)}</ul>
        </Notice>
      )}
    </div>
  );
}

function SitesStep({ settings }: { settings: Settings; done: () => void }) {
  const { data } = useLoad(() => get<SitePlan>("/api/site-plan"), [settings]);
  if (!data || !data.sites.length) return null;
  return (
    <div className="card">
      <h2>Searches on LinkedIn and Naukri</h2>
      <p>
        Claude opens these in your own browser, where you are signed in, and reads the results; it never logs in for you.
        To run them, use <code>/job-hunt search</code> in Claude Code. You can also open one yourself to check it.
      </p>
      {data.sites.map((s) => (
        <div key={s.site}>
          <h3>{s.label} <span className="muted small">({MODE_TEXT[s.mode] || s.mode})</span></h3>
          <ul>
            {s.pages.map((p) => {
              const link = safeLink(p.url);
              return (
                <li key={p.url}>
                  {link ? <a href={link} target="_blank" rel="noopener noreferrer">{p.query}</a> : p.query}
                  <span className="muted"> · {p.place}</span>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
}
