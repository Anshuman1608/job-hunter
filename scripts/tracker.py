"""Job tracker command line. Every command prints JSON.

Run from the project folder:
    uv run python scripts/tracker.py <command> [options]
    uv run python scripts/tracker.py --help
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import db


class TrackerError(Exception):
    pass


def out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def get_app(con, app_id: int) -> dict:
    rows = db.applications(con, "a.id = ?", (app_id,))
    if not rows:
        raise TrackerError(f"No application with id {app_id}.")
    return rows[0]


def change_status(con, app_id: int, new_status: str, reason: str | None,
                  email_id: int | None = None, when: str | None = None) -> dict:
    if new_status not in db.STATUSES:
        raise TrackerError(f"Unknown status '{new_status}'. Valid: {', '.join(db.STATUSES)}.")
    app = get_app(con, app_id)
    when = when or db.now()
    if app["status"] == new_status:
        return {"app_id": app_id, "status": new_status, "changed": False}
    con.execute("UPDATE applications SET status = ?, status_updated_at = ? WHERE id = ?",
                (new_status, when, app_id))
    con.execute("INSERT INTO status_history (application_id, old_status, new_status, changed_at, reason, email_id) "
                "VALUES (?, ?, ?, ?, ?, ?)", (app_id, app["status"], new_status, when, reason, email_id))
    return {"app_id": app_id, "company": app["company"], "title": app["title"],
            "old_status": app["status"], "status": new_status, "changed": True}


# ---------------------------------------------------------------- commands

def cmd_init(con, a):
    return {"database": str(db.DB_PATH), "ok": True}


def cmd_backup(con, a):
    return {"backup": db.backup()}


def cmd_add_job(con, a):
    key = db.dedupe_key(a.company, a.title, a.location)
    existing = con.execute("SELECT * FROM jobs WHERE dedupe_key = ? OR (url IS NOT NULL AND url != '' AND url = ?)",
                           (key, a.url)).fetchone()
    if existing:
        app = con.execute("SELECT id, status FROM applications WHERE job_id = ?", (existing["id"],)).fetchone()
        return {"job_id": existing["id"], "duplicate": True, "decision": existing["decision"],
                "application": dict(app) if app else None}
    description = a.description
    if a.description_file:
        description = Path(a.description_file).read_text(encoding="utf-8", errors="replace")
    cur = con.execute(
        "INSERT INTO jobs (company, title, location, remote, url, source, description, posted_date, salary, "
        "match_score, match_notes, decision, dedupe_key, first_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (a.company.strip(), a.title.strip(), a.location, int(a.remote), a.url, a.source, description,
         a.posted_date, a.salary, a.score, a.match_notes, "shortlisted" if a.shortlist else "new", key, db.now()))
    return {"job_id": cur.lastrowid, "duplicate": False}


def cmd_score_job(con, a):
    n = con.execute("UPDATE jobs SET match_score = ?, match_notes = COALESCE(?, match_notes) WHERE id = ?",
                    (a.score, a.match_notes, a.job_id)).rowcount
    if not n:
        raise TrackerError(f"No job with id {a.job_id}.")
    return {"job_id": a.job_id, "match_score": a.score}


def cmd_decide_job(con, a):
    job = con.execute("SELECT decision FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    if not job:
        raise TrackerError(f"No job with id {a.job_id}.")
    if job["decision"] == "applied":
        raise TrackerError("That job already has an application; change the application status instead.")
    con.execute("UPDATE jobs SET decision = ?, skip_reason = ? WHERE id = ?",
                (a.decision, a.reason if a.decision == "skipped" else None, a.job_id))
    return {"job_id": a.job_id, "decision": a.decision}


def cmd_jobs(con, a):
    where, params = [], []
    if a.decision:
        where.append("decision = ?"); params.append(a.decision)
    if a.min_score is not None:
        where.append("match_score >= ?"); params.append(a.min_score)
    if a.unscored:
        where.append("match_score IS NULL")
    if a.max_tier is not None:
        where.append("location_tier <= ?"); params.append(a.max_tier)
    sql = ("SELECT id AS job_id, company, title, location, location_tier, source, posted_date, salary, "
           "pre_score, match_score, match_notes, decision, skip_reason, url FROM jobs")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(match_score, pre_score) DESC, location_tier, first_seen DESC LIMIT ?"
    return [dict(r) for r in con.execute(sql, (*params, a.limit))]


def cmd_job(con, a):
    row = con.execute("SELECT * FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    if not row:
        raise TrackerError(f"No job with id {a.job_id}.")
    job = dict(row)
    job.pop("dedupe_key")
    return job


def cmd_apply(con, a):
    job = con.execute("SELECT * FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    if not job:
        raise TrackerError(f"No job with id {a.job_id}.")
    when = db.parse_when(a.applied_at) or db.now()
    existing = con.execute("SELECT id, status FROM applications WHERE job_id = ?", (a.job_id,)).fetchone()
    if existing and existing["status"] != "apply_failed":
        raise TrackerError(f"Already applied to this job (application {existing['id']}, status {existing['status']}).")
    if existing:  # retry after a failed attempt
        con.execute("UPDATE applications SET applied_at = ?, method = COALESCE(?, method), "
                    "resume_file = COALESCE(?, resume_file), cover_letter_file = COALESCE(?, cover_letter_file), "
                    "screenshot_file = COALESCE(?, screenshot_file), notes = COALESCE(?, notes) WHERE id = ?",
                    (when, a.method, a.resume, a.cover_letter, a.screenshot, a.notes, existing["id"]))
        app_id = existing["id"]
        change_status(con, app_id, a.status, a.reason or "retry", when=when)
    else:
        cur = con.execute(
            "INSERT INTO applications (job_id, applied_at, method, status, status_updated_at, resume_file, "
            "cover_letter_file, screenshot_file, notes) VALUES (?,?,?,?,?,?,?,?,?)",
            (a.job_id, when, a.method, a.status, when, a.resume, a.cover_letter, a.screenshot, a.notes))
        app_id = cur.lastrowid
        con.execute("INSERT INTO status_history (application_id, old_status, new_status, changed_at, reason) "
                    "VALUES (?, NULL, ?, ?, ?)", (app_id, a.status, when, a.reason))
    if a.status != "apply_failed":
        con.execute("UPDATE jobs SET decision = 'applied', skip_reason = NULL WHERE id = ?", (a.job_id,))
    return {"app_id": app_id, "job_id": a.job_id, "company": job["company"], "title": job["title"],
            "status": a.status, "applied_at": when}


def cmd_set_status(con, a):
    return change_status(con, a.app_id, a.status, a.reason, a.email_id, db.parse_when(a.when))


def cmd_set_next(con, a):
    get_app(con, a.app_id)
    con.execute("UPDATE applications SET next_action = ?, next_action_due = ? WHERE id = ?",
                (a.action or None, db.parse_when(a.due) if a.action else None, a.app_id))
    return {"app_id": a.app_id, "next_action": a.action or None, "due": a.due if a.action else None}


def cmd_note(con, a):
    app = get_app(con, a.app_id)
    line = f"[{db.now()[:10]}] {a.text}"
    notes = f"{app['notes']}\n{line}" if app["notes"] else line
    con.execute("UPDATE applications SET notes = ? WHERE id = ?", (notes, a.app_id))
    return {"app_id": a.app_id, "notes": notes}


def cmd_add_contact(con, a):
    email = a.email.strip().lower()
    last = db.parse_when(a.last_contact)
    row = con.execute("SELECT * FROM contacts WHERE email = ?", (email,)).fetchone()
    if row:
        con.execute(
            "UPDATE contacts SET name = COALESCE(?, name), phone = COALESCE(?, phone), company = COALESCE(?, company), "
            "role = COALESCE(?, role), notes = COALESCE(?, notes), "
            "last_contact = MAX(COALESCE(last_contact, ''), COALESCE(?, '')) WHERE id = ?",
            (a.name, a.phone, a.company, a.role, a.notes, last, row["id"]))
        return {"contact_id": row["id"], "created": False}
    cur = con.execute("INSERT INTO contacts (name, email, phone, company, role, first_seen, last_contact, notes) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (a.name, email, a.phone, a.company, a.role, db.now(), last, a.notes))
    return {"contact_id": cur.lastrowid, "created": True}


def cmd_add_email(con, a):
    if a.category not in db.EMAIL_CATEGORIES:
        raise TrackerError(f"Unknown category '{a.category}'. Valid: {', '.join(db.EMAIL_CATEGORIES)}.")
    row = con.execute("SELECT id FROM emails WHERE gmail_message_id = ?", (a.message_id,)).fetchone()
    if row:
        return {"email_id": row["id"], "duplicate": True}
    if a.app_id is not None:
        get_app(con, a.app_id)
    received = db.parse_when(a.received_at)
    cur = con.execute(
        "INSERT INTO emails (gmail_message_id, application_id, contact_id, sender, subject, received_at, "
        "category, summary, saved_path) VALUES (?,?,?,?,?,?,?,?,?)",
        (a.message_id, a.app_id, a.contact_id, a.sender, a.subject, received, a.category, a.summary, a.saved_path))
    if a.contact_id and received:
        con.execute("UPDATE contacts SET last_contact = MAX(COALESCE(last_contact, ''), ?) WHERE id = ?",
                    (received, a.contact_id))
    return {"email_id": cur.lastrowid, "duplicate": False}


def cmd_add_interview(con, a):
    get_app(con, a.app_id)
    cur = con.execute("INSERT INTO interviews (application_id, round, scheduled_at, mode, link, interviewer) "
                      "VALUES (?,?,?,?,?,?)",
                      (a.app_id, a.round, db.parse_when(a.scheduled_at), a.mode, a.link, a.interviewer))
    result = {"interview_id": cur.lastrowid}
    if get_app(con, a.app_id)["status"] in (*db.WAITING, "assessment", "ghosted"):
        result["status_change"] = change_status(con, a.app_id, "interview", "interview scheduled")
    return result


def cmd_interview_outcome(con, a):
    n = con.execute("UPDATE interviews SET outcome = ? WHERE id = ?", (a.outcome, a.interview_id)).rowcount
    if not n:
        raise TrackerError(f"No interview with id {a.interview_id}.")
    return {"interview_id": a.interview_id, "outcome": a.outcome}


def cmd_list(con, a):
    where, params = [], []
    if a.status:
        where.append("a.status = ?"); params.append(a.status)
    if a.month:
        where.append("substr(a.applied_at, 1, 7) = ?"); params.append(a.month)
    if a.company:
        where.append("j.company LIKE ?"); params.append(f"%{a.company}%")
    rows = db.applications(con, " AND ".join(where), tuple(params))
    keep = ("app_id", "applied_at", "company", "title", "location", "status", "status_updated_at",
            "match_score", "source", "next_action", "next_action_due", "url")
    return [{k: r[k] for k in keep} for r in rows]


def cmd_show(con, a):
    app = get_app(con, a.app_id)
    app["history"] = [dict(r) for r in con.execute(
        "SELECT old_status, new_status, changed_at, reason, email_id FROM status_history "
        "WHERE application_id = ? ORDER BY id", (a.app_id,))]
    app["emails"] = [dict(r) for r in con.execute(
        "SELECT id AS email_id, sender, subject, received_at, category, summary, saved_path FROM emails "
        "WHERE application_id = ? ORDER BY received_at", (a.app_id,))]
    app["interviews"] = [dict(r) for r in con.execute(
        "SELECT id AS interview_id, round, scheduled_at, mode, link, interviewer, outcome FROM interviews "
        "WHERE application_id = ? ORDER BY scheduled_at", (a.app_id,))]
    app["contacts"] = [dict(r) for r in con.execute(
        "SELECT id AS contact_id, name, email, phone, role, last_contact FROM contacts "
        "WHERE lower(company) = lower(?)", (app["company"],))]
    return app


def cmd_find(con, a):
    q = f"%{a.query}%"
    apps = db.applications(con, "j.company LIKE ? OR j.title LIKE ?", (q, q))
    contacts = [dict(r) for r in con.execute(
        "SELECT id AS contact_id, name, email, company, role, last_contact FROM contacts "
        "WHERE name LIKE ? OR email LIKE ? OR company LIKE ?", (q, q, q))]
    keep = ("app_id", "applied_at", "company", "title", "status", "url")
    return {"applications": [{k: r[k] for k in keep} for r in apps], "contacts": contacts}


def cmd_companies(con, a):
    """Companies with applications, for matching incoming emails."""
    return [dict(r) for r in con.execute(
        "SELECT j.company, COUNT(*) AS applications, MIN(a.applied_at) AS first_applied, "
        "group_concat(a.id || ':' || j.title || ' [' || a.status || ']', ' ; ') AS roles "
        "FROM applications a JOIN jobs j ON j.id = a.job_id GROUP BY lower(j.company) ORDER BY j.company")]


def cmd_stats(con, a):
    return db.compute_stats(con)


def cmd_due(con, a):
    items = db.due_items(con, a.followup_days, a.ghost_days)
    if a.mark_ghosted:
        items["marked_ghosted"] = [
            change_status(con, g["app_id"], "ghosted", f"no reply in {g['days_idle']} days")
            for g in items["ghost_candidates"]]
    slim = ("app_id", "company", "title", "status", "applied_at", "days_idle",
            "next_action", "next_action_due", "overdue", "url")
    for key in ("next_actions", "followups_due", "ghost_candidates"):
        items[key] = [{k: r[k] for k in slim if k in r} for r in items[key]]
    return items


def cmd_meta(con, a):
    if a.value is not None:
        con.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (a.key, a.value))
    row = con.execute("SELECT value FROM meta WHERE key = ?", (a.key,)).fetchone()
    return {a.key: row["value"] if row else None}


def cmd_log_run(con, a):
    cur = con.execute("INSERT INTO runs (started_at, finished_at, jobs_found, jobs_applied, emails_processed, notes) "
                      "VALUES (?,?,?,?,?,?)",
                      (db.parse_when(a.started_at) or db.now(), db.now(), a.jobs_found, a.jobs_applied,
                       a.emails_processed, a.notes))
    return {"run_id": cur.lastrowid}


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Job application tracker")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, help_text):
        sp = sub.add_parser(name, help=help_text)
        sp.set_defaults(func=func)
        return sp

    add("init", cmd_init, "create the database if missing")
    add("backup", cmd_backup, "copy the database to data/backups")

    s = add("add-job", cmd_add_job, "record a job posting (deduplicated)")
    s.add_argument("--company", required=True); s.add_argument("--title", required=True)
    s.add_argument("--location"); s.add_argument("--remote", action="store_true")
    s.add_argument("--url"); s.add_argument("--source")
    s.add_argument("--description"); s.add_argument("--description-file")
    s.add_argument("--posted-date"); s.add_argument("--salary")
    s.add_argument("--score", type=int); s.add_argument("--match-notes")
    s.add_argument("--shortlist", action="store_true")

    s = add("score-job", cmd_score_job, "set the match score of a job")
    s.add_argument("--job-id", type=int, required=True); s.add_argument("--score", type=int, required=True)
    s.add_argument("--match-notes")

    s = add("decide-job", cmd_decide_job, "mark a job shortlisted, skipped or new")
    s.add_argument("--job-id", type=int, required=True)
    s.add_argument("--decision", choices=["new", "shortlisted", "skipped"], required=True)
    s.add_argument("--reason")

    s = add("jobs", cmd_jobs, "list job postings")
    s.add_argument("--decision", choices=["new", "shortlisted", "skipped", "applied"])
    s.add_argument("--min-score", type=int); s.add_argument("--limit", type=int, default=50)
    s.add_argument("--unscored", action="store_true", help="only jobs Claude has not scored yet")
    s.add_argument("--max-tier", type=int, help="only jobs in location tiers up to this priority")

    s = add("job", cmd_job, "full detail of one job posting, including its description")
    s.add_argument("--job-id", type=int, required=True)

    s = add("apply", cmd_apply, "record an application for a job")
    s.add_argument("--job-id", type=int, required=True)
    s.add_argument("--applied-at", help="YYYY-MM-DD [HH:MM]; default now")
    s.add_argument("--method", help="e.g. greenhouse, lever, workday, linkedin, naukri, email, manual")
    s.add_argument("--status", default="applied", choices=["applied", "apply_failed"])
    s.add_argument("--reason", help="why it failed, when status is apply_failed")
    s.add_argument("--resume"); s.add_argument("--cover-letter"); s.add_argument("--screenshot")
    s.add_argument("--notes")

    s = add("set-status", cmd_set_status, "change an application's status")
    s.add_argument("--app-id", type=int, required=True)
    s.add_argument("--status", required=True, choices=db.STATUSES)
    s.add_argument("--reason"); s.add_argument("--email-id", type=int)
    s.add_argument("--when", help="when the change happened; default now")

    s = add("set-next", cmd_set_next, "set or clear the next action (empty --action clears)")
    s.add_argument("--app-id", type=int, required=True)
    s.add_argument("--action", default=""); s.add_argument("--due")

    s = add("note", cmd_note, "append a dated note to an application")
    s.add_argument("--app-id", type=int, required=True); s.add_argument("--text", required=True)

    s = add("add-contact", cmd_add_contact, "add or update an HR contact (keyed by email)")
    s.add_argument("--email", required=True); s.add_argument("--name"); s.add_argument("--phone")
    s.add_argument("--company"); s.add_argument("--role"); s.add_argument("--notes")
    s.add_argument("--last-contact")

    s = add("add-email", cmd_add_email, "log an email (deduplicated by message id)")
    s.add_argument("--message-id", required=True); s.add_argument("--app-id", type=int)
    s.add_argument("--contact-id", type=int); s.add_argument("--sender"); s.add_argument("--subject")
    s.add_argument("--received-at"); s.add_argument("--category", required=True)
    s.add_argument("--summary"); s.add_argument("--saved-path")

    s = add("add-interview", cmd_add_interview, "record an interview round")
    s.add_argument("--app-id", type=int, required=True); s.add_argument("--round")
    s.add_argument("--scheduled-at", required=True); s.add_argument("--mode")
    s.add_argument("--link"); s.add_argument("--interviewer")

    s = add("interview-outcome", cmd_interview_outcome, "record how an interview went")
    s.add_argument("--interview-id", type=int, required=True); s.add_argument("--outcome", required=True)

    s = add("list", cmd_list, "list applications")
    s.add_argument("--status", choices=db.STATUSES); s.add_argument("--month", help="YYYY-MM")
    s.add_argument("--company")

    s = add("show", cmd_show, "full detail of one application")
    s.add_argument("--app-id", type=int, required=True)

    s = add("find", cmd_find, "search applications and contacts by text")
    s.add_argument("--query", required=True)

    add("companies", cmd_companies, "companies applied to, with roles")
    add("stats", cmd_stats, "summary numbers")

    s = add("due", cmd_due, "interviews, next actions, follow-ups due, ghost candidates")
    s.add_argument("--followup-days", type=int, default=7); s.add_argument("--ghost-days", type=int, default=30)
    s.add_argument("--mark-ghosted", action="store_true")

    s = add("meta", cmd_meta, "get or set a stored value, e.g. last_gmail_sync")
    s.add_argument("--key", required=True); s.add_argument("--value")

    s = add("log-run", cmd_log_run, "record a finished run")
    s.add_argument("--started-at"); s.add_argument("--jobs-found", type=int, default=0)
    s.add_argument("--jobs-applied", type=int, default=0); s.add_argument("--emails-processed", type=int, default=0)
    s.add_argument("--notes")
    return p


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    con = db.connect()
    try:
        with con:
            result = args.func(con, args)
    except (TrackerError, ValueError) as e:
        out({"error": str(e)})
        return 1
    finally:
        con.close()
    out(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
