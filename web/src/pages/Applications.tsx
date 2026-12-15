import { useState } from "react";
import { Application, ApplicationDetail, get, post, query, STATUSES } from "../api";
import { Notice, Source, day, safeLink, useLoad } from "../ui";

export default function Applications() {
  const [status, setStatus] = useState("");
  const [openId, setOpenId] = useState<number | null>(null);
  const { data, error, loading, reload } = useLoad(() => get<Application[]>(`/api/applications${query({ status })}`), [status]);

  return (
    <section>
      <h1>Applications</h1>
      <div className="toolbar">
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="">Every status</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>{nice(s)}</option>
          ))}
        </select>
      </div>
      {error && <Notice kind="error">{error}</Notice>}
      {loading && !data && <p className="muted">Loading…</p>}
      {data && data.length === 0 && <p className="muted">No applications yet.</p>}
      {data && data.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th>Role</th>
              <th>Status</th>
              <th>Applied</th>
              <th>Source</th>
              <th>Next action</th>
            </tr>
          </thead>
          <tbody>
            {data.map((a) => (
              <tr key={a.app_id}>
                <td>
                  <button className="link" onClick={() => setOpenId(a.app_id)}><strong>{a.title}</strong></button>
                  <div className="muted">{a.company}</div>
                </td>
                <td><span className={`status status-${a.status}`}>{nice(a.status)}</span></td>
                <td>{day(a.applied_at)}</td>
                <td><Source source={a.source} /></td>
                <td>{a.next_action ? `${a.next_action}${a.next_action_due ? ` (by ${day(a.next_action_due)})` : ""}` : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {openId !== null && <AppPanel id={openId} close={() => { setOpenId(null); reload(); }} />}
    </section>
  );
}

export function nice(status: string) {
  return { apply_failed: "Not sent", ghosted: "No reply", acknowledged: "Received" }[status] || status.charAt(0).toUpperCase() + status.slice(1);
}

function AppPanel({ id, close }: { id: number; close: () => void }) {
  const { data, error, reload } = useLoad(() => get<ApplicationDetail>(`/api/applications/${id}`), [id]);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [next, setNext] = useState({ action: "", due: "" });

  async function run(path: string, body: unknown, done: string) {
    try {
      await post(path, body);
      setMessage({ kind: "ok", text: done });
      reload();
    } catch (e) {
      setMessage({ kind: "error", text: (e as Error).message });
    }
  }

  async function changeStatus(status: string) {
    const reason = window.prompt(`Why is it now "${nice(status)}"? (for example: email from the recruiter)`, "");
    if (reason === null) return;
    try {
      await post(`/api/applications/${id}/status`, { status, reason: reason || "updated in the web app" });
      setMessage({ kind: "ok", text: `Status is now ${nice(status)}.` });
      reload();
    } catch (e) {
      const text = (e as Error).message;
      if (/--force/.test(text) && window.confirm(`${text.replace(/ If this is a correction.*/, "")}\n\nIs this a correction? Change it anyway?`)) {
        await run(`/api/applications/${id}/status`, { status, reason: `correction: ${reason || "web app"}`, force: true }, `Status corrected to ${nice(status)}.`);
      } else {
        setMessage({ kind: "error", text });
      }
    }
  }

  const link = safeLink(data?.url);
  return (
    <div className="overlay" onClick={close}>
      <aside className="panel" onClick={(e) => e.stopPropagation()} aria-label="Application details">
        <button className="close" onClick={close} aria-label="Close">×</button>
        {error && <Notice kind="error">{error}</Notice>}
        {message && <Notice kind={message.kind}>{message.text}</Notice>}
        {data && (
          <>
            <h2>{data.title}</h2>
            <p><strong>{data.company}</strong> · applied {day(data.applied_at)} · <Source source={data.source} /> {link && <a href={link} target="_blank" rel="noopener noreferrer">posting</a>}</p>
            <label className="field">
              Status
              <select value={data.status} onChange={(e) => changeStatus(e.target.value)}>
                {STATUSES.map((s) => <option key={s} value={s}>{nice(s)}</option>)}
              </select>
            </label>
            <div className="field">
              Next action
              <div className="row">
                <input placeholder={data.next_action || "e.g. send a follow-up"} value={next.action} onChange={(e) => setNext({ ...next, action: e.target.value })} />
                <input type="date" value={next.due} onChange={(e) => setNext({ ...next, due: e.target.value })} aria-label="Due date" />
                <button className="btn btn-small" onClick={() => run(`/api/applications/${id}/next`, next, next.action ? "Next action saved." : "Next action cleared.")}>Save</button>
              </div>
            </div>
            <h3>History</h3>
            <ul className="timeline">
              {data.history.map((h, i) => (
                <li key={i}><span className="muted">{h.changed_at.slice(0, 16)}</span> {nice(h.new_status)}{h.reason ? `: ${h.reason}` : ""}</li>
              ))}
            </ul>
            {data.interviews.length > 0 && (
              <>
                <h3>Interviews</h3>
                <ul>{data.interviews.map((i) => <li key={i.interview_id}>{i.round || "Interview"}: {i.scheduled_at.slice(0, 16)} {i.outcome ? `(${i.outcome})` : ""}</li>)}</ul>
              </>
            )}
            {data.emails.length > 0 && (
              <>
                <h3>Emails</h3>
                <ul>{data.emails.map((m) => <li key={m.email_id}><span className="muted">{day(m.received_at)}</span> {m.subject} <span className="muted">({m.category})</span></li>)}</ul>
              </>
            )}
            {data.notes && (
              <>
                <h3>Notes</h3>
                <pre className="description">{data.notes}</pre>
              </>
            )}
          </>
        )}
      </aside>
    </div>
  );
}
