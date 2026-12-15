import { useState } from "react";
import { Decision, get, Job, JobDetail, post, query } from "../api";
import { Notice, Score, Source, day, safeLink, useLoad } from "../ui";

const VIEWS: { id: string; label: string; decisions: string }[] = [
  { id: "review", label: "To review", decisions: "new,review" },
  { id: "shortlisted", label: "Shortlisted", decisions: "shortlisted" },
  { id: "approved", label: "Approved to apply", decisions: "approved" },
  { id: "applied", label: "Applied", decisions: "applied" },
  { id: "skipped", label: "Skipped", decisions: "skipped" },
];

export default function Jobs() {
  const [view, setView] = useState("review");
  const [text, setText] = useState("");
  const [source, setSource] = useState("");
  const [openId, setOpenId] = useState<number | null>(null);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const decisions = VIEWS.find((v) => v.id === view)!.decisions;
  const { data, error, loading, reload } = useLoad(
    () => get<Job[]>(`/api/jobs${query({ decision: decisions, q: text, source })}`),
    [decisions, text, source],
  );

  async function decide(job: Job, decision: Decision, reason?: string) {
    try {
      await post(`/api/jobs/${job.job_id}/decision`, { decision, reason });
      setMessage({ kind: "ok", text: `${job.company}, ${job.title}: ${describe(decision)}.` });
      reload();
    } catch (e) {
      setMessage({ kind: "error", text: (e as Error).message });
    }
  }

  return (
    <section>
      <h1>Jobs</h1>
      <div className="toolbar">
        <div className="segmented" role="tablist">
          {VIEWS.map((v) => (
            <button key={v.id} role="tab" aria-selected={view === v.id} className={view === v.id ? "seg active" : "seg"} onClick={() => setView(v.id)}>
              {v.label}
            </button>
          ))}
        </div>
        <input type="search" placeholder="Company, title or place" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search jobs" />
        <select value={source} onChange={(e) => setSource(e.target.value)} aria-label="Source">
          <option value="">All sources</option>
          <option value="linkedin">LinkedIn</option>
          <option value="naukri">Naukri</option>
          <option value="greenhouse">Greenhouse</option>
          <option value="lever">Lever</option>
          <option value="ashby">Ashby</option>
          <option value="manual">Added by you</option>
        </select>
      </div>
      {view === "approved" && (
        <Notice>
          Approved jobs wait for Claude Code: run <code>/job-hunt apply approved</code>. Claude fills each form, shows
          you every field, and the final submit still asks you.
        </Notice>
      )}
      {message && <Notice kind={message.kind}>{message.text}</Notice>}
      {error && <Notice kind="error">{error}</Notice>}
      {loading && !data && <p className="muted">Loading…</p>}
      {data && data.length === 0 && <p className="muted">Nothing here yet.</p>}
      {data && data.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th>Score</th>
              <th>Role</th>
              <th>Where</th>
              <th>Source</th>
              <th>Posted</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {data.map((job) => (
              <tr key={job.job_id} className={job.eligibility === "ineligible" ? "dim" : ""}>
                <td><Score match={job.match_score} pre={job.pre_score} /></td>
                <td>
                  <button className="link" onClick={() => setOpenId(job.job_id)}>
                    <strong>{job.title}</strong>
                  </button>
                  <div className="muted">{job.company}</div>
                  {job.eligibility !== "eligible" && (
                    <div className="warn-text">{job.eligibility === "ineligible" ? "Not eligible" : "Check eligibility"}: {job.eligibility_reason}</div>
                  )}
                </td>
                <td>{job.location}</td>
                <td><Source source={job.source} /></td>
                <td>{day(job.posted_date) || day(job.first_seen)}</td>
                <td className="actions">
                  <Actions job={job} decide={decide} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {openId !== null && <JobPanel id={openId} close={() => setOpenId(null)} decide={async (job, d, r) => { await decide(job, d, r); setOpenId(null); }} />}
    </section>
  );
}

function describe(decision: Decision) {
  return { new: "moved back to review", review: "moved to review", shortlisted: "shortlisted", approved: "approved to apply", skipped: "skipped", applied: "applied" }[decision];
}

function Actions({ job, decide }: { job: Job; decide: (job: Job, d: Decision, reason?: string) => void }) {
  if (job.decision === "applied") return <span className="muted">Applied</span>;
  const ineligible = job.eligibility === "ineligible";
  return (
    <>
      {job.decision !== "approved" && (
        <button className="btn btn-primary btn-small" disabled={ineligible} title={ineligible ? "Not eligible" : "Claude applies to it on the next run, asking you first"} onClick={() => decide(job, "approved")}>
          Approve
        </button>
      )}
      {job.decision !== "shortlisted" && job.decision !== "approved" && (
        <button className="btn btn-small" disabled={ineligible} onClick={() => decide(job, "shortlisted")}>Shortlist</button>
      )}
      {job.decision !== "skipped" ? (
        <button
          className="btn btn-small"
          onClick={() => {
            const reason = window.prompt("Why skip it? (helps tune the search)", "not a fit");
            if (reason !== null) decide(job, "skipped", reason || "not a fit");
          }}
        >
          Skip
        </button>
      ) : (
        <button className="btn btn-small" onClick={() => decide(job, "new")}>Restore</button>
      )}
    </>
  );
}

function JobPanel({ id, close, decide }: { id: number; close: () => void; decide: (job: Job, d: Decision, reason?: string) => Promise<void> }) {
  const { data, error } = useLoad(() => get<JobDetail>(`/api/jobs/${id}`), [id]);
  const link = safeLink(data?.url);
  return (
    <div className="overlay" onClick={close}>
      <aside className="panel" onClick={(e) => e.stopPropagation()} aria-label="Job details">
        <button className="close" onClick={close} aria-label="Close">×</button>
        {error && <Notice kind="error">{error}</Notice>}
        {data && (
          <>
            <h2>{data.title}</h2>
            <p>
              <strong>{data.company}</strong> · {data.location} · <Source source={data.source} />
            </p>
            <p>
              <Score match={data.match_score} pre={data.pre_score} /> {data.match_notes}
            </p>
            {data.salary && <p>Pay: {data.salary}</p>}
            {data.changed_since_scored ? <Notice kind="warn">The posting changed after it was scored.</Notice> : null}
            {data.closed_at && <Notice kind="warn">This posting closed on {day(data.closed_at)}.</Notice>}
            <div className="row">
              {link && (
                <a className="btn" href={link} target="_blank" rel="noopener noreferrer">
                  Open posting
                </a>
              )}
              {data.decision !== "applied" && data.eligibility !== "ineligible" && (
                <button className="btn btn-primary" onClick={() => decide(data, "approved")}>Approve to apply</button>
              )}
            </div>
            <h3>Description</h3>
            <pre className="description">{data.description || "No description stored yet. Claude reads the full posting before scoring it."}</pre>
          </>
        )}
      </aside>
    </div>
  );
}
