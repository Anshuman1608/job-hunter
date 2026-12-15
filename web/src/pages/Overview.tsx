import { get, Overview as OverviewData } from "../api";
import { Command, Notice, day, useLoad } from "../ui";

export default function Overview({ go }: { go: (page: string) => void }) {
  const { data, error, loading } = useLoad(() => get<OverviewData>("/api/overview"));
  if (loading && !data) return <p className="muted">Loading…</p>;
  if (error) return <Notice kind="error">{error}</Notice>;
  if (!data) return null;

  const jobs = data.jobs.by_decision;
  const approved = jobs.approved || 0;
  const toReview = (jobs.new || 0) + (jobs.review || 0);
  const due = data.due;
  const urgent = [
    ...(due.upcoming_interviews || []).map((i) => `Interview: ${i.company}, ${i.title} on ${i.scheduled_at.slice(0, 16)}`),
    ...due.next_actions.filter((a) => a.overdue).map((a) => `Overdue: ${a.next_action} (${a.company}, due ${day(a.next_action_due)})`),
  ];

  return (
    <section>
      <h1>{data.name ? `Hello, ${data.name.split(" ")[0]}` : "Your job search"}</h1>

      {!data.setup.ready && (
        <div className="card">
          <h2>Finish setup</h2>
          <ol className="steps">
            {data.setup.steps.map((s) => (
              <li key={s.step} className={s.done ? "done" : ""}>
                {s.done ? "✓ " : ""}
                {s.step}
              </li>
            ))}
          </ol>
          <p>
            Upload your resume and choose your preferences on the <a onClick={() => go("setup")}>Setup</a> page. Claude
            then writes your profile from the resume (facts only) and builds the search; run this in Claude Code:
          </p>
          <Command text="/job-hunt setup" />
        </div>
      )}

      {urgent.length > 0 && (
        <div className="card attention">
          <h2>Needs you first</h2>
          <ul>{urgent.map((u) => <li key={u}>{u}</li>)}</ul>
        </div>
      )}

      <div className="tiles">
        <Tile label="Jobs to review" value={toReview} hint={`${data.jobs.unscored} not read by Claude yet`} onClick={() => go("jobs")} />
        <Tile label="Shortlisted" value={jobs.shortlisted || 0} onClick={() => go("jobs")} />
        <Tile label="Approved to apply" value={approved} onClick={() => go("jobs")} />
        <Tile label="Applied" value={data.stats.total_applied} hint={`${data.stats.awaiting_reply} awaiting reply`} onClick={() => go("applications")} />
        <Tile label="Reply rate" value={`${data.stats.response_rate_pct}%`} hint={`${data.stats.interviewed} interviews, ${data.stats.offers} offers`} />
      </div>

      <div className="card">
        <h2>Next steps in Claude Code</h2>
        <p className="muted">These run in Claude Code, started in your job hunter folder. Copy one and paste it there.</p>
        {approved > 0 && (
          <>
            <p>
              <strong>{approved}</strong> job{approved === 1 ? " is" : "s are"} approved. Claude fills each form and
              shows it to you; every submission still asks for your yes.
            </p>
            <Command text="/job-hunt apply approved" />
          </>
        )}
        <p>Find new jobs (company boards, remote boards{Object.keys(data.sites).length ? `, ${Object.keys(data.sites).map(label).join(" and ")}` : ""}) and score them:</p>
        <Command text="/job-hunt search" />
        <p>Read replies from your mailbox and update statuses:</p>
        <Command text="/job-hunt check" />
      </div>

      {(due.followups_due.length > 0 || due.ghost_candidates.length > 0) && (
        <div className="card">
          <h2>Quiet applications</h2>
          <ul>
            {due.followups_due.map((f) => (
              <li key={`f${f.app_id}`}>{f.company}, {f.title}: no reply for {f.days_idle} days. A follow-up may help.</li>
            ))}
            {due.ghost_candidates.map((g) => (
              <li key={`g${g.app_id}`}>{g.company}, {g.title}: silent for {g.days_idle} days.</li>
            ))}
          </ul>
          <Command text="/job-hunt followup" />
        </div>
      )}
    </section>
  );
}

function label(site: string) {
  return site === "linkedin" ? "LinkedIn" : site === "naukri" ? "Naukri" : site;
}

function Tile({ label, value, hint, onClick }: { label: string; value: number | string; hint?: string; onClick?: () => void }) {
  return (
    <button type="button" className="tile" onClick={onClick} disabled={!onClick}>
      <span className="tile-value">{value}</span>
      <span className="tile-label">{label}</span>
      {hint && <span className="tile-hint">{hint}</span>}
    </button>
  );
}
