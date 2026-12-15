"""Database layer for the job tracker: schema, connection, shared queries."""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent                 # where the code is


def installed_as_plugin(root: Path = ROOT) -> bool:
    """True when the code sits in Claude Code's plugin cache (~/.claude/plugins/cache/...)."""
    parts = [p.lower() for p in root.parts]
    return any(a == "plugins" and b == "cache" for a, b in zip(parts, parts[1:]))


def _home() -> Path:
    """Where the user's own files live: data/, config/ and the browser profile.

    A cloned project keeps them beside the code. An installed plugin keeps them in
    ~/job-hunter, because its code folder is replaced on every update. JOB_HUNTER_HOME
    names another folder in either case.
    """
    chosen = os.environ.get("JOB_HUNTER_HOME")
    if chosen:
        return Path(chosen).expanduser()
    return Path.home() / "job-hunter" if installed_as_plugin() else ROOT


HOME = _home()
DATA = Path(os.environ.get("JOB_HUNTER_DATA") or HOME / "data")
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

# Status rules. A move is allowed without --force when it goes forward, sideways within the
# same stage, or to a side exit. Anything else (backwards, or out of a closed application)
# needs --force and a reason, because emails arrive out of order and people correct mistakes.
STAGE = {"applied": 0, "acknowledged": 1, "assessment": 2, "interview": 2, "offer": 3, "accepted": 4}
CLOSED = ("rejected", "withdrawn", "accepted")
SIDE_EXITS = ("rejected", "withdrawn", "ghosted")


def transition_problem(old: str | None, new: str) -> str | None:
    """Why a status change needs --force, or None when it is a normal move."""
    if old is None or old == new:
        return None
    if old in CLOSED:
        return f"the application is closed ({old})"
    if old == "apply_failed":
        return None if new == "applied" else "a failed application can only be retried"
    if new == "apply_failed":
        return "apply_failed is only for an application that was never submitted"
    if old == "ghosted" or new in SIDE_EXITS:
        return None                       # a late reply revives a ghosted application
    if STAGE[new] < STAGE[old]:
        return f"{new} is an earlier stage than {old}"
    return None


# approved: the user approved applying (from the web app or the chat); the next run applies to it.
JOB_DECISIONS = ("new", "review", "shortlisted", "approved", "skipped", "applied")
ELIGIBILITY = ("eligible", "check", "ineligible")
RUN_TYPES = ("full", "search", "check", "apply", "scheduled")
ATTEMPT_MINUTES = 30          # how long a prepared submission attempt stays usable


def live_attempt(con, job_id: int | None = None):
    """The prepared, unexpired submission attempt (for one job, or the newest of any)."""
    sql = ("SELECT s.*, j.company, j.title, j.url FROM submission_attempts s JOIN jobs j ON j.id = s.job_id "
           "WHERE s.status = 'prepared' AND s.expires_at > ?")
    params: list = [now()]
    if job_id is not None:
        sql += " AND s.job_id = ?"
        params.append(job_id)
    return con.execute(sql + " ORDER BY s.id DESC LIMIT 1", params).fetchone()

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
    decision TEXT NOT NULL DEFAULT 'new',      -- new | review | shortlisted | approved | skipped | applied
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
    existed = DB_PATH.exists() and DB_PATH.stat().st_size > 0
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _migrate(con, existed)
    return con


def _add_columns(con, columns: list[tuple[str, str, str]]) -> None:
    for table, column, kind in columns:
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _step_1(con) -> None:
    """Search results: the rule-based score and the location tier."""
    _add_columns(con, [("jobs", "pre_score", "INTEGER"), ("jobs", "location_tier", "INTEGER")])


def _step_2(con) -> None:
    """v2 foundations: campaigns, eligibility apart from the score, and runs that have a start."""
    _add_columns(con, [
        ("jobs", "campaign", "TEXT NOT NULL DEFAULT 'default'"),
        ("jobs", "eligibility", "TEXT NOT NULL DEFAULT 'eligible'"),
        ("jobs", "eligibility_reason", "TEXT"),
        ("runs", "type", "TEXT"),
        ("runs", "status", "TEXT NOT NULL DEFAULT 'finished'"),
    ])
    # v1 recorded an unstated remote region as a note; carry it over as "check".
    con.execute("UPDATE jobs SET eligibility = 'check', eligibility_reason = 'remote, region not stated' "
                "WHERE eligibility = 'eligible' AND match_notes LIKE '%region not stated%'")


def _step_3(con) -> None:
    """The submission gate: one row per application about to be submitted through the browser."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS submission_attempts (
            id INTEGER PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            run_id INTEGER,
            domain TEXT,
            status TEXT NOT NULL DEFAULT 'prepared',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            opened_at TEXT,
            prompted_at TEXT,
            prompts INTEGER NOT NULL DEFAULT 0,
            closed_at TEXT,
            note TEXT
        )""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_attempts_status ON submission_attempts(status)")


def _step_4(con) -> None:
    """Posting hygiene: which board a job came from, whether it is still open, what it pays."""
    _add_columns(con, [
        ("jobs", "board", "TEXT"),                       # "greenhouse:acme" for a company board
        ("jobs", "description_hash", "TEXT"),
        ("jobs", "changed_since_scored", "INTEGER NOT NULL DEFAULT 0"),
        ("jobs", "missing_fetches", "INTEGER NOT NULL DEFAULT 0"),
        ("jobs", "closed_at", "TEXT"),
        ("jobs", "repost_of", "INTEGER"),
        ("jobs", "salary_min", "REAL"), ("jobs", "salary_max", "REAL"),
        ("jobs", "salary_currency", "TEXT"), ("jobs", "salary_period", "TEXT"),
    ])
    con.execute("""
        CREATE TABLE IF NOT EXISTS source_state (
            board TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            last_fetch_at TEXT,
            last_complete_at TEXT,
            last_complete_count INTEGER,
            last_count INTEGER,
            last_kept INTEGER,
            complete INTEGER,
            suspect_streak INTEGER NOT NULL DEFAULT 0,
            error TEXT
        )""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_jobs_board ON jobs(board)")


# Ordered upgrade steps. Each must be safe to run on a database that already has its changes,
# because databases from before schema_version existed are upgraded from step 1.
MIGRATIONS = [_step_1, _step_2, _step_3, _step_4]
SCHEMA_VERSION = len(MIGRATIONS)


def schema_version(con) -> int:
    row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def _migrate(con, existed: bool) -> None:
    current = schema_version(con)
    if current > SCHEMA_VERSION:
        raise RuntimeError(f"This database is from a newer version (schema {current}, this code knows "
                           f"{SCHEMA_VERSION}). Update the code before using it.")
    if current == SCHEMA_VERSION:
        return
    if existed:
        backup()                          # keep a copy of the database as it was before upgrading
    with con:
        for step in MIGRATIONS[current:]:
            step(con)
        con.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),))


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
       j.salary, j.match_score, j.match_notes, j.posted_date, j.campaign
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
