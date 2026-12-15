"""Job tracker command line. Every command prints JSON.

Run from the project folder:
    uv run python scripts/tracker.py <command> [options]
    uv run python scripts/tracker.py --help
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import config
import db
import gate
import hygiene
import salary
from matching import Blocklist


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
                  email_id: int | None = None, when: str | None = None, force: bool = False) -> dict:
    if new_status not in db.STATUSES:
        raise TrackerError(f"Unknown status '{new_status}'. Valid: {', '.join(db.STATUSES)}.")
    app = get_app(con, app_id)
    when = when or db.now()
    if app["status"] == new_status:
        return {"app_id": app_id, "status": new_status, "changed": False}
    problem = db.transition_problem(app["status"], new_status)
    if problem:
        if not force:
            raise TrackerError(f"Not changed: {problem}. If this is a correction, repeat with --force and a --reason.")
        if not reason:
            raise TrackerError("--force needs a --reason saying why the status is being corrected.")
        reason = f"[forced] {reason}"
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
    pay = salary.parse(a.salary) or {}
    cur = con.execute(
        "INSERT INTO jobs (company, title, location, remote, url, source, description, posted_date, salary, "
        "match_score, match_notes, decision, dedupe_key, first_seen, description_hash, salary_min, salary_max, "
        "salary_currency, salary_period) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (a.company.strip(), a.title.strip(), a.location, int(a.remote), a.url, a.source, description,
         a.posted_date, a.salary, a.score, a.match_notes, "shortlisted" if a.shortlist else "new", key, db.now(),
         hygiene.description_hash(description), pay.get("min"), pay.get("max"), pay.get("currency"),
         pay.get("period")))
    return {"job_id": cur.lastrowid, "duplicate": False}


def cmd_score_job(con, a):
    if a.eligibility == "ineligible" and not a.eligibility_reason:
        raise TrackerError("--eligibility ineligible needs an --eligibility-reason.")
    n = con.execute("UPDATE jobs SET match_score = ?, match_notes = COALESCE(?, match_notes), "
                    "changed_since_scored = 0, eligibility = COALESCE(?, eligibility), "
                    "eligibility_reason = CASE WHEN ? IS NULL THEN eligibility_reason ELSE ? END WHERE id = ?",
                    (a.score, a.match_notes, a.eligibility, a.eligibility, a.eligibility_reason, a.job_id)).rowcount
    if not n:
        raise TrackerError(f"No job with id {a.job_id}.")
    job = con.execute("SELECT eligibility, eligibility_reason FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    return {"job_id": a.job_id, "match_score": a.score, "eligibility": job["eligibility"],
            "eligibility_reason": job["eligibility_reason"]}


def cmd_decide_job(con, a):
    job = con.execute("SELECT decision, eligibility, eligibility_reason, closed_at FROM jobs WHERE id = ?",
                      (a.job_id,)).fetchone()
    if not job:
        raise TrackerError(f"No job with id {a.job_id}.")
    if job["decision"] == "applied":
        raise TrackerError("That job already has an application; change the application status instead.")
    if a.decision in ("shortlisted", "approved") and job["closed_at"]:
        raise TrackerError(f"That posting closed on {job['closed_at'][:10]}: its company board no longer lists it.")
    if a.decision in ("shortlisted", "approved") and job["eligibility"] == "ineligible":
        raise TrackerError(f"That job is marked ineligible ({job['eligibility_reason']}), so it cannot be "
                           "shortlisted or approved whatever its score. Change the eligibility first if that is wrong.")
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
    if a.campaign:
        where.append("campaign = ?"); params.append(a.campaign)
    if not a.include_closed:
        where.append("closed_at IS NULL")
    sql = ("SELECT id AS job_id, company, title, location, location_tier, source, posted_date, salary, "
           "pre_score, match_score, match_notes, eligibility, eligibility_reason, decision, skip_reason, "
           "campaign, closed_at, changed_since_scored, repost_of, url FROM jobs")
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


def running_run(con):
    return con.execute("SELECT id, type, started_at FROM runs WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()


def cap_problem(con) -> str | None:
    """Why another application would go past max_applications_per_run, or None.

    Counted since the start of the run in progress, or over the last six hours when no run
    was started.
    """
    cap = config.load_optional().prefs.get("max_applications_per_run")
    if not cap:
        return None
    run = running_run(con)
    since = run["started_at"] if run else (dt.datetime.now() - dt.timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    done = con.execute("SELECT COUNT(*) FROM applications WHERE status != 'apply_failed' AND applied_at >= ? "
                       "AND lower(COALESCE(method, '')) != 'manual'", (since,)).fetchone()[0]
    if done >= cap:
        scope = f"run {run['id']}" if run else "the last six hours"
        return (f"{done} applications already made in {scope}, and max_applications_per_run is {cap}. "
                "Use --override-cap only if the user asked for more.")
    return None


def check_run_cap(con, a, when: str) -> None:
    """Refuse an application beyond max_applications_per_run.

    Applications the user made themselves (--method manual, or dated another day) are records
    of the past and are not limited.
    """
    if a.status != "applied" or a.override_cap or (a.method or "").lower() == "manual" or when[:10] != db.now()[:10]:
        return
    problem = cap_problem(con)
    if problem:
        raise TrackerError(f"Not recorded: {problem}")


def cmd_prepare_apply(con, a):
    """Check that a job may be applied to, and open a submission attempt for the browser gate."""
    job = con.execute("SELECT * FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    if not job:
        raise TrackerError(f"No job with id {a.job_id}.")
    prefs = config.load_optional().prefs
    run = running_run(con)
    existing = con.execute("SELECT id, status FROM applications WHERE job_id = ?", (a.job_id,)).fetchone()
    problems = []
    if existing and existing["status"] != "apply_failed":
        problems.append(f"already applied (application {existing['id']}, status {existing['status']})")
    if Blocklist(prefs.get("company_blocklist") or []).blocks(job["company"]):
        problems.append(f"{job['company']} is on the company blocklist")
    if job["decision"] == "skipped":
        problems.append(f"the job was skipped ({job['skip_reason'] or 'no reason recorded'}); "
                        "shortlist it again first if the user wants it")
    if job["eligibility"] == "ineligible":
        problems.append(f"the job is marked ineligible ({job['eligibility_reason'] or 'no reason recorded'})")
    if job["closed_at"]:
        problems.append(f"the posting closed on {job['closed_at'][:10]}: its company board no longer lists it")
    if job["changed_since_scored"]:
        problems.append("the posting's description changed after it was scored; read it again "
                        "(tracker.py job) and score it again first")
    if run and run["type"] == "scheduled":
        problems.append("a scheduled run never applies; applications need the user present")
    if not job["url"]:
        problems.append("the job has no URL")
    elif gate.off_site(prefs, gate.host_of(job["url"])):
        problems.append(f"{gate.off_site(prefs, gate.host_of(job['url']))} is turned off in preferences (sites)")
    if not a.override_cap:
        cap = cap_problem(con)
        if cap:
            problems.append(cap)
    if problems:
        raise TrackerError("Not prepared: " + "; ".join(problems) + ".")

    host = gate.host_of(job["url"])
    assisted = gate.assisted_site(prefs, host)
    stamp = db.now()
    expires = (dt.datetime.now() + dt.timedelta(minutes=db.ATTEMPT_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    # one application at a time: an older open attempt is replaced
    con.execute("UPDATE submission_attempts SET status = 'cancelled', closed_at = ?, note = 'replaced' "
                "WHERE status = 'prepared'", (stamp,))
    attempt_id = con.execute(
        "INSERT INTO submission_attempts (job_id, run_id, domain, created_at, expires_at) VALUES (?,?,?,?,?)",
        (a.job_id, run["id"] if run else None, host, stamp, expires)).lastrowid
    one_click = gate.one_click_apply(host)
    if assisted:
        submit = "the user clicks the final submit button themselves (assisted site)"
    elif one_click:
        submit = ("on this site the Apply button itself sends the application, so that click raises the "
                  "approval prompt naming this company and role")
    else:
        submit = "the submit click raises an approval prompt naming this company and role"
    return {"attempt_id": attempt_id, "job_id": a.job_id, "company": job["company"], "title": job["title"],
            "url": job["url"], "expires_at": expires, "site_mode": (gate.site_of(prefs, host) or (None, None))[1],
            "submit": submit,
            "if_redirected": (f"If the posting sends you to the company's own application form, run "
                              f"tracker.py attempt-form --attempt-id {attempt_id} --url <form address> "
                              "before filling it, so the gate checks the right site."),
            "then": f"tracker.py apply --attempt-id {attempt_id} --method <site> ... once it is submitted, or "
                    f"tracker.py cancel-attempt --attempt-id {attempt_id} if it is not going ahead"}


def cmd_attempt_form(con, a):
    """The posting led to another site's form (a LinkedIn or Naukri listing that applies on the
    company's own site): move the open attempt to that site, so the gate judges the right one."""
    row = con.execute("SELECT s.*, j.url FROM submission_attempts s JOIN jobs j ON j.id = s.job_id "
                      "WHERE s.id = ?", (a.attempt_id,)).fetchone()
    if not row:
        raise TrackerError(f"No submission attempt with id {a.attempt_id}.")
    if row["status"] != "prepared" or row["expires_at"] <= db.now():
        raise TrackerError(f"Attempt {a.attempt_id} is no longer open; run prepare-apply again.")
    url = (a.url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise TrackerError("--url must be the http(s) address of the application form.")
    host = gate.host_of(url)
    prefs = config.load_optional().prefs
    if gate.off_site(prefs, host):
        raise TrackerError(f"{gate.off_site(prefs, host)} is turned off in preferences (sites).")
    note = f"form on {host} (from {gate.host_of(row['url'])})"
    con.execute("UPDATE submission_attempts SET domain = ?, opened_at = NULL, note = ? WHERE id = ?",
                (host, note, a.attempt_id))
    assisted = gate.assisted_site(prefs, host)
    return {"attempt_id": a.attempt_id, "domain": host,
            "submit": "the user clicks the final submit button themselves (assisted site)" if assisted else
                      "the submit click raises an approval prompt naming this company and role"}


def cmd_cancel_attempt(con, a):
    row = con.execute("SELECT id, status FROM submission_attempts WHERE id = ?", (a.attempt_id,)).fetchone()
    if not row:
        raise TrackerError(f"No submission attempt with id {a.attempt_id}.")
    if row["status"] == "prepared":
        con.execute("UPDATE submission_attempts SET status = 'cancelled', closed_at = ?, note = ? WHERE id = ?",
                    (db.now(), a.reason, a.attempt_id))
    return {"attempt_id": a.attempt_id, "status": "cancelled" if row["status"] == "prepared" else row["status"]}


def cmd_apply(con, a):
    attempt = None
    if a.attempt_id is not None:
        attempt = con.execute("SELECT * FROM submission_attempts WHERE id = ?", (a.attempt_id,)).fetchone()
        if not attempt:
            raise TrackerError(f"No submission attempt with id {a.attempt_id}.")
        if a.job_id is not None and a.job_id != attempt["job_id"]:
            raise TrackerError(f"Attempt {a.attempt_id} is for job {attempt['job_id']}, not job {a.job_id}.")
        if attempt["status"] == "used":
            raise TrackerError(f"Attempt {a.attempt_id} was already recorded.")
        a.job_id = attempt["job_id"]
    if a.job_id is None:
        raise TrackerError("Give --attempt-id (from prepare-apply) or --job-id.")
    job = con.execute("SELECT * FROM jobs WHERE id = ?", (a.job_id,)).fetchone()
    if not job:
        raise TrackerError(f"No job with id {a.job_id}.")
    when = db.parse_when(a.applied_at) or db.now()
    existing = con.execute("SELECT id, status FROM applications WHERE job_id = ?", (a.job_id,)).fetchone()
    if existing and existing["status"] != "apply_failed":
        raise TrackerError(f"Already applied to this job (application {existing['id']}, status {existing['status']}).")
    check_run_cap(con, a, when)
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
    result = {"app_id": app_id, "job_id": a.job_id, "company": job["company"], "title": job["title"],
              "status": a.status, "applied_at": when}
    # close the attempt this application came from; the record itself is never refused for lack
    # of one, because the tracker has to hold what really happened
    closed = con.execute(
        "UPDATE submission_attempts SET status = ?, closed_at = ?, note = COALESCE(?, note) "
        "WHERE job_id = ? AND status = 'prepared'",
        ("used" if a.status == "applied" else "cancelled", db.now(), a.reason, a.job_id)).rowcount
    if attempt is not None and attempt["status"] == "cancelled" and a.status == "applied":
        con.execute("UPDATE submission_attempts SET status = 'used', closed_at = ? WHERE id = ?",
                    (db.now(), attempt["id"]))
        closed = 1
    by_browser = a.status == "applied" and (a.method or "").lower() != "manual" and when[:10] == db.now()[:10]
    if by_browser and not closed:
        result["warning"] = ("Recorded, but no prepared submission attempt covered it. Run prepare-apply "
                             "before opening an application form, so the checks and the approval prompt apply.")
    return result


def cmd_set_status(con, a):
    return change_status(con, a.app_id, a.status, a.reason, a.email_id, db.parse_when(a.when), force=a.force)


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


def cmd_contacts(con, a):
    """People already known at a company, from past emails and notes. Nothing is looked up online."""
    q = f"%{a.company}%"
    people = [dict(r) for r in con.execute(
        "SELECT c.id AS contact_id, c.name, c.email, c.phone, c.company, c.role, c.first_seen, c.last_contact, "
        "c.notes, (SELECT COUNT(*) FROM emails e WHERE e.contact_id = c.id) AS emails FROM contacts c "
        "WHERE c.company LIKE ? ORDER BY COALESCE(c.last_contact, c.first_seen) DESC", (q,))]
    keep = ("app_id", "applied_at", "title", "status", "company")
    apps = [{k: r[k] for k in keep} for r in db.applications(con, "j.company LIKE ?", (q,))]
    open_jobs = [dict(r) for r in con.execute(
        "SELECT id AS job_id, title, decision, match_score, url FROM jobs WHERE company LIKE ? "
        "AND decision IN ('new', 'review', 'shortlisted') AND closed_at IS NULL ORDER BY id DESC LIMIT 10", (q,))]
    return {"company": a.company, "contacts": people, "applications": apps, "open_jobs": open_jobs,
            "note": "Contacts come only from the user's own mail and what they told you. To find someone new, "
                    "the user searches themselves; any message is a draft for them to send, never sent for them."}


def cmd_stats(con, a):
    return db.compute_stats(con)


def cmd_due(con, a):
    prefs = config.load_optional().prefs       # the same thresholds the dashboard uses
    followup = a.followup_days if a.followup_days is not None else prefs["followup_after_days"]
    ghost = a.ghost_days if a.ghost_days is not None else prefs["ghosted_after_days"]
    items = db.due_items(con, followup, ghost)
    items["thresholds"] = {"followup_after_days": followup, "ghosted_after_days": ghost}
    if a.mark_ghosted:
        items["marked_ghosted"] = [
            change_status(con, g["app_id"], "ghosted", f"no reply in {g['days_idle']} days")
            for g in items["ghost_candidates"]]
    slim = ("app_id", "company", "title", "status", "applied_at", "days_idle",
            "next_action", "next_action_due", "overdue", "url")
    for key in ("next_actions", "followups_due", "ghost_candidates"):
        items[key] = [{k: r[k] for k in slim if k in r} for r in items[key]]
    return items


def cmd_run_start(con, a):
    """Open a run. Runs left open by a crash or an abandoned session are closed and reported."""
    left_open = [dict(r) for r in con.execute(
        "SELECT id AS run_id, type, started_at, jobs_found, jobs_applied, emails_processed FROM runs "
        "WHERE status = 'running' ORDER BY id")]
    con.execute("UPDATE runs SET status = 'interrupted' WHERE status = 'running'")
    cur = con.execute("INSERT INTO runs (started_at, type, status) VALUES (?, ?, 'running')", (db.now(), a.type))
    return {"run_id": cur.lastrowid, "type": a.type, "interrupted_runs": left_open}


def cmd_run_end(con, a):
    run = con.execute("SELECT id, status FROM runs WHERE id = ?", (a.run_id,)).fetchone() if a.run_id else running_run(con)
    if not run:
        raise TrackerError("No run in progress to end." if not a.run_id else f"No run with id {a.run_id}.")
    con.execute("UPDATE runs SET finished_at = ?, status = 'finished', jobs_found = ?, jobs_applied = ?, "
                "emails_processed = ?, notes = ? WHERE id = ?",
                (db.now(), a.jobs_found, a.jobs_applied, a.emails_processed, a.notes, run["id"]))
    return {"run_id": run["id"], "status": "finished"}


def cmd_runs(con, a):
    return [dict(r) for r in con.execute(
        "SELECT id AS run_id, type, status, started_at, finished_at, jobs_found, jobs_applied, emails_processed, "
        "notes FROM runs ORDER BY id DESC LIMIT ?", (a.limit,))]


def cmd_meta(con, a):
    if a.value is not None:
        con.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (a.key, a.value))
    row = con.execute("SELECT value FROM meta WHERE key = ?", (a.key,)).fetchone()
    return {a.key: row["value"] if row else None}


def cmd_log_run(con, a):
    """Record a whole run after the fact. Ends the run in progress if run-start opened one."""
    run = running_run(con)
    if run:
        con.execute("UPDATE runs SET finished_at = ?, status = 'finished', jobs_found = ?, jobs_applied = ?, "
                    "emails_processed = ?, notes = ? WHERE id = ?",
                    (db.now(), a.jobs_found, a.jobs_applied, a.emails_processed, a.notes, run["id"]))
        return {"run_id": run["id"]}
    cur = con.execute("INSERT INTO runs (started_at, finished_at, jobs_found, jobs_applied, emails_processed, notes, "
                      "type, status) VALUES (?,?,?,?,?,?,'full','finished')",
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
    s.add_argument("--eligibility", choices=db.ELIGIBILITY,
                   help="can the candidate apply at all: work authorisation, region, clearance, language")
    s.add_argument("--eligibility-reason")

    s = add("decide-job", cmd_decide_job, "mark a job shortlisted, approved to apply, skipped, new or for review")
    s.add_argument("--job-id", type=int, required=True)
    s.add_argument("--decision", choices=["new", "review", "shortlisted", "approved", "skipped"], required=True)
    s.add_argument("--reason")

    s = add("jobs", cmd_jobs, "list job postings")
    s.add_argument("--decision", choices=db.JOB_DECISIONS)
    s.add_argument("--campaign")
    s.add_argument("--min-score", type=int); s.add_argument("--limit", type=int, default=50)
    s.add_argument("--unscored", action="store_true", help="only jobs Claude has not scored yet")
    s.add_argument("--max-tier", type=int, help="only jobs in location tiers up to this priority")
    s.add_argument("--include-closed", action="store_true", help="also list postings that have closed")

    s = add("job", cmd_job, "full detail of one job posting, including its description")
    s.add_argument("--job-id", type=int, required=True)

    s = add("prepare-apply", cmd_prepare_apply,
            "check a job may be applied to and open a submission attempt; run before opening the form")
    s.add_argument("--job-id", type=int, required=True)
    s.add_argument("--override-cap", action="store_true",
                   help="go past max_applications_per_run; only when the user asked for more")

    s = add("attempt-form", cmd_attempt_form,
            "the posting sent you to another site's form: point the open attempt at that site")
    s.add_argument("--attempt-id", type=int, required=True)
    s.add_argument("--url", required=True, help="the address of the application form")

    s = add("cancel-attempt", cmd_cancel_attempt, "close a submission attempt that is not going ahead")
    s.add_argument("--attempt-id", type=int, required=True)
    s.add_argument("--reason")

    s = add("apply", cmd_apply, "record an application for a job")
    s.add_argument("--attempt-id", type=int, help="the attempt from prepare-apply")
    s.add_argument("--job-id", type=int, help="the job, when recording without an attempt (a manual application)")
    s.add_argument("--applied-at", help="YYYY-MM-DD [HH:MM]; default now")
    s.add_argument("--method", help="e.g. greenhouse, lever, workday, linkedin, naukri, email, manual")
    s.add_argument("--status", default="applied", choices=["applied", "apply_failed"])
    s.add_argument("--reason", help="why it failed, when status is apply_failed")
    s.add_argument("--resume"); s.add_argument("--cover-letter"); s.add_argument("--screenshot")
    s.add_argument("--notes")
    s.add_argument("--override-cap", action="store_true",
                   help="record it even past max_applications_per_run; only when the user asked for more")

    s = add("set-status", cmd_set_status, "change an application's status")
    s.add_argument("--app-id", type=int, required=True)
    s.add_argument("--status", required=True, choices=db.STATUSES)
    s.add_argument("--reason"); s.add_argument("--email-id", type=int)
    s.add_argument("--when", help="when the change happened; default now")
    s.add_argument("--force", action="store_true",
                   help="allow a backward move or a change to a closed application; needs --reason")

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

    s = add("contacts", cmd_contacts, "people already known at a company")
    s.add_argument("--company", required=True)
    add("stats", cmd_stats, "summary numbers")

    s = add("due", cmd_due, "interviews, next actions, follow-ups due, ghost candidates")
    s.add_argument("--followup-days", type=int, help="default: followup_after_days in preferences, else 7")
    s.add_argument("--ghost-days", type=int, help="default: ghosted_after_days in preferences, else 30")
    s.add_argument("--mark-ghosted", action="store_true")

    s = add("run-start", cmd_run_start, "open a run; reports any run that was left unfinished")
    s.add_argument("--type", choices=db.RUN_TYPES, default="full")

    s = add("run-end", cmd_run_end, "close the run in progress with its counts")
    s.add_argument("--run-id", type=int); s.add_argument("--jobs-found", type=int, default=0)
    s.add_argument("--jobs-applied", type=int, default=0); s.add_argument("--emails-processed", type=int, default=0)
    s.add_argument("--notes")

    s = add("runs", cmd_runs, "recent runs, newest first")
    s.add_argument("--limit", type=int, default=10)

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
    except (TrackerError, ValueError, config.ConfigError) as e:
        out({"error": str(e)})
        return 1
    finally:
        con.close()
    out(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
