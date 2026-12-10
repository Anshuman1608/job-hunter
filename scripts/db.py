"""Database layer for the job tracker: schema, connection, shared queries."""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("JOB_HUNTER_DATA", ROOT / "data"))
DB_PATH = DATA / "tracker.db"
BACKUPS = DATA / "backups"

# Application lifecycle. Order matters for display.
STATUSES = [
    "applied", "acknowledged", "assessment", "interview", "offer", "accepted",
    "rejected", "withdrawn", "ghosted", "apply_failed",
]
WAITING = ("applied", "acknowledged")
RESPONDED = ("assessment", "interview", "offer", "accepted", "rejected")
REACHED_INTERVIEW = ("interview", "offer", "accepted")
REACHED_OFFER = ("offer", "accepted")

EMAIL_CATEGORIES = [
    "acknowledgement", "assessment", "interview", "needs_reply",
    "rejection", "offer", "recruiter_outreach", "other",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    remote INTEGER DEFAULT 0,
    url TEXT,
    source TEXT,
    description TEXT,
    posted_date TEXT,
    salary TEXT,
    match_score INTEGER,
    match_notes TEXT,
    decision TEXT NOT NULL DEFAULT 'new',      -- new | shortlisted | skipped | applied
    skip_reason TEXT,
    dedupe_key TEXT NOT NULL UNIQUE,
    first_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_url ON jobs(url);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
    applied_at TEXT NOT NULL,
    method TEXT,
    status TEXT NOT NULL,
    status_updated_at TEXT NOT NULL,
    resume_file TEXT,
    cover_letter_file TEXT,
    screenshot_file TEXT,
    next_action TEXT,
    next_action_due TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    old_status TEXT,
    new_status TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    reason TEXT,
    email_id INTEGER REFERENCES emails(id)
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    name TEXT,
    email TEXT NOT NULL UNIQUE,
    phone TEXT,
    company TEXT,
    role TEXT,
    first_seen TEXT NOT NULL,
    last_contact TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY,
    gmail_message_id TEXT NOT NULL UNIQUE,
    application_id INTEGER REFERENCES applications(id),
    contact_id INTEGER REFERENCES contacts(id),
    sender TEXT,
    subject TEXT,
    received_at TEXT,
    category TEXT,
    summary TEXT,
    saved_path TEXT
);

CREATE TABLE IF NOT EXISTS interviews (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    round TEXT,
    scheduled_at TEXT,
    mode TEXT,
    link TEXT,
    interviewer TEXT,
    outcome TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    jobs_found INTEGER DEFAULT 0,
    jobs_applied INTEGER DEFAULT 0,
    emails_processed INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today() -> dt.date:
    return dt.date.today()


def parse_when(value: str | None) -> str | None:
    """Accept 'YYYY-MM-DD', 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD HH:MM:SS'. Returns a full timestamp."""
    if not value:
        return None
    value = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(value, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date '{value}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM.")


def dedupe_key(company: str, title: str, location: str | None) -> str:
    squash = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())
    return f"{squash(company)}|{squash(title)}|{squash(location)}"


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


# Columns added after the first release: (table, column, type)
ADDED_COLUMNS = [
    ("jobs", "pre_score", "INTEGER"),       # rule-based score from search.py
    ("jobs", "location_tier", "INTEGER"),   # priority tier from preferences.json, 1 = best
]


def _migrate(con) -> None:
    for table, column, kind in ADDED_COLUMNS:
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def backup(keep: int = 30) -> str | None:
    """Copy the database to data/backups with a timestamp; keep the newest `keep` copies."""
    if not DB_PATH.exists():
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    target = BACKUPS / f"tracker-{dt.datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    old = sorted(BACKUPS.glob("tracker-*.db"))[:-keep]
    for f in old:
        f.unlink()
    return str(target)


def days_since(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    return (today() - dt.datetime.strptime(timestamp[:10], "%Y-%m-%d").date()).days


APP_SELECT = """
SELECT a.id AS app_id, a.applied_at, a.method, a.status, a.status_updated_at,
       a.resume_file, a.cover_letter_file, a.screenshot_file,
       a.next_action, a.next_action_due, a.notes,
       j.id AS job_id, j.company, j.title, j.location, j.remote, j.url, j.source,
       j.salary, j.match_score, j.match_notes, j.posted_date
FROM applications a JOIN jobs j ON j.id = a.job_id
"""


def applications(con, where: str = "", params: tuple = ()) -> list[dict]:
    sql = APP_SELECT + (f" WHERE {where}" if where else "") + " ORDER BY a.applied_at DESC, a.id DESC"
    return [dict(r) for r in con.execute(sql, params)]


def compute_stats(con) -> dict:
    apps = applications(con, "a.status != 'apply_failed'")
    total = len(apps)
    ids_reached = lambda statuses: {
        r[0] for r in con.execute(
            f"SELECT DISTINCT application_id FROM status_history "
            f"WHERE new_status IN ({','.join('?' * len(statuses))})", statuses)
    }
    live = {a["app_id"] for a in apps}
    responded = len(ids_reached(RESPONDED) & live)
    interviewed = len(ids_reached(REACHED_INTERVIEW) & live)
    offers = len(ids_reached(REACHED_OFFER) & live)

    by_status: dict[str, int] = {}
    by_month: dict[str, int] = {}
    by_source: dict[str, dict] = {}
    responded_ids = ids_reached(RESPONDED)
    for a in apps:
        by_status[a["status"]] = by_status.get(a["status"], 0) + 1
        month = a["applied_at"][:7]
        by_month[month] = by_month.get(month, 0) + 1
        src = by_source.setdefault(a["source"] or "unknown", {"applied": 0, "responded": 0})
        src["applied"] += 1
        if a["app_id"] in responded_ids:
            src["responded"] += 1

    pct = lambda n: round(100 * n / total, 1) if total else 0.0
    return {
        "total_applied": total,
        "awaiting_reply": sum(by_status.get(s, 0) for s in WAITING),
        "responded": responded,
        "response_rate_pct": pct(responded),
        "interviewed": interviewed,
        "interview_rate_pct": pct(interviewed),
        "offers": offers,
        "apply_failed": con.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'apply_failed'").fetchone()[0],
        "by_status": {s: by_status[s] for s in STATUSES if s in by_status},
        "by_month": dict(sorted(by_month.items())),
        "by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1]["applied"])),
        "jobs_seen": con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
        "jobs_skipped": con.execute("SELECT COUNT(*) FROM jobs WHERE decision = 'skipped'").fetchone()[0],
    }


def due_items(con, followup_days: int = 7, ghost_days: int = 30) -> dict:
    """Things that need attention: upcoming interviews, dated next actions, stale applications."""
    today_s = today().isoformat()
    interviews = [dict(r) for r in con.execute(
        """SELECT i.id AS interview_id, i.round, i.scheduled_at, i.mode, i.link, i.interviewer,
                  a.id AS app_id, j.company, j.title
           FROM interviews i JOIN applications a ON a.id = i.application_id
           JOIN jobs j ON j.id = a.job_id
           WHERE (i.outcome IS NULL OR i.outcome = '') AND substr(i.scheduled_at, 1, 10) >= ?
           ORDER BY i.scheduled_at""", (today_s,))]
    actions = applications(con, "a.next_action IS NOT NULL AND a.next_action != ''")
    actions.sort(key=lambda a: a["next_action_due"] or "9999")
    for a in actions:
        a["overdue"] = bool(a["next_action_due"] and a["next_action_due"][:10] < today_s)

    followups, ghost_candidates = [], []
    for a in applications(con, f"a.status IN ({','.join('?' * len(WAITING))})", WAITING):
        idle = days_since(a["status_updated_at"])
        a["days_idle"] = idle
        if idle is None:
            continue
        if idle >= ghost_days:
            ghost_candidates.append(a)
        elif idle >= followup_days:
            followups.append(a)
    return {
        "upcoming_interviews": interviews,
        "next_actions": actions,
        "followups_due": followups,
        "ghost_candidates": ghost_candidates,
    }
