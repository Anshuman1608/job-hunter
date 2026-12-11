"""Keeping stored postings honest: closed, reposted and changed postings, and the state of each source.

A company board lists only its live openings, so a stored job that is no longer listed has
closed. That conclusion is only safe from a complete fetch:

  * a job is marked closed when it is missing from two complete fetches of its board in a row;
  * an incomplete fetch (a failed request, a page limit) closes nothing;
  * if a board suddenly lists fewer than half the postings it had, nothing is closed and the
    board is reported as a possible source problem. After three such fetches in a row the
    smaller board is accepted as real.
"""
from __future__ import annotations

import hashlib
import re

import db

MISSES_TO_CLOSE = 2
SUSPECT_FETCHES = 3          # this many shrunken fetches in a row are believed
MIN_COUNT_FOR_DROP_CHECK = 6


def description_hash(text: str | None) -> str | None:
    text = re.sub(r"\s+", " ", (text or "")).strip().lower()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text else None


def _squash(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def record_sources(con, states: list[dict]) -> dict:
    """Store what each fetch reported and close or reopen jobs on boards that were read in full.

    states: one dict per fetch: {source, board, complete, total, kept, live, error}.
    Returns {closed, reopened, suspect, incomplete}.
    """
    now = db.now()
    closed, reopened, suspect, incomplete = [], [], [], []
    for s in states:
        board = s["board"]
        row = con.execute("SELECT * FROM source_state WHERE board = ?", (board,)).fetchone()
        previous = row["last_complete_count"] if row else None
        streak = row["suspect_streak"] if row else 0
        complete = bool(s.get("complete")) and not s.get("error")
        live = s.get("live")
        believable = True
        if complete and live is not None and previous and previous >= MIN_COUNT_FOR_DROP_CHECK \
                and len(live) < previous / 2:
            streak += 1
            believable = streak >= SUSPECT_FETCHES
            if not believable:
                suspect.append({"board": board, "was": previous, "now": len(live),
                                "note": "far fewer postings than last time; nothing was closed"})
        elif complete:
            streak = 0
        if not complete:
            incomplete.append({"board": board, "error": s.get("error") or "the fetch was partial"})
        counted = complete and believable
        con.execute(
            "INSERT INTO source_state (board, source, last_fetch_at, last_complete_at, last_complete_count, "
            "last_count, last_kept, complete, suspect_streak, error) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(board) DO UPDATE SET source = excluded.source, last_fetch_at = excluded.last_fetch_at, "
            "last_complete_at = COALESCE(excluded.last_complete_at, last_complete_at), "
            "last_complete_count = COALESCE(excluded.last_complete_count, last_complete_count), "
            "last_count = excluded.last_count, last_kept = excluded.last_kept, complete = excluded.complete, "
            "suspect_streak = excluded.suspect_streak, error = excluded.error",
            (board, s["source"], now, now if counted else None,
             len(live) if counted and live is not None else None,
             len(live) if live is not None else s.get("total"), s.get("kept"), int(complete),
             0 if counted else streak, s.get("error")))
        if not counted or live is None:
            continue
        for job in con.execute("SELECT id, company, title, url, missing_fetches, closed_at FROM jobs "
                               "WHERE board = ? AND url IS NOT NULL", (board,)).fetchall():
            if job["url"] in live:
                if job["closed_at"]:
                    reopened.append({"job_id": job["id"], "company": job["company"], "title": job["title"]})
                if job["closed_at"] or job["missing_fetches"]:
                    con.execute("UPDATE jobs SET missing_fetches = 0, closed_at = NULL WHERE id = ?", (job["id"],))
            elif not job["closed_at"]:
                misses = job["missing_fetches"] + 1
                if misses >= MISSES_TO_CLOSE:
                    con.execute("UPDATE jobs SET missing_fetches = ?, closed_at = ? WHERE id = ?",
                                (misses, now, job["id"]))
                    closed.append({"job_id": job["id"], "company": job["company"], "title": job["title"]})
                else:
                    con.execute("UPDATE jobs SET missing_fetches = ? WHERE id = ?", (misses, job["id"]))
    return {"closed": closed, "reopened": reopened, "suspect": suspect, "incomplete": incomplete}


def adopt_boards(con, companies: dict, kinds) -> None:
    """Give jobs stored before boards were recorded their board, from the company list."""
    for kind in kinds:
        for token, name in (companies.get(kind) or {}).items():
            con.execute("UPDATE jobs SET board = ? WHERE board IS NULL AND source = ? AND company = ?",
                        (f"{kind}:{token}", kind, name))


def earlier_posting(con, company: str, title: str):
    """A closed posting with the same company and title: the new one is a repost of it."""
    for row in con.execute(
            "SELECT j.id, j.company, j.title, j.first_seen, j.closed_at, a.applied_at, a.status FROM jobs j "
            "LEFT JOIN applications a ON a.job_id = j.id WHERE j.closed_at IS NOT NULL ORDER BY j.id DESC"):
        if _squash(row["company"]) == _squash(company) and _squash(row["title"]) == _squash(title):
            return row
    return None


def note_change(con, job_id: int, description: str | None) -> bool:
    """Compare a re-fetched description with the stored one. True when a scored job has changed."""
    new = description_hash(description)
    if not new:
        return False
    row = con.execute("SELECT description_hash, description, match_score FROM jobs WHERE id = ?", (job_id,)).fetchone()
    old = row["description_hash"] or description_hash(row["description"])
    if old == new:
        if not row["description_hash"]:
            con.execute("UPDATE jobs SET description_hash = ? WHERE id = ?", (new, job_id))
        return False
    scored = row["match_score"] is not None
    con.execute("UPDATE jobs SET description = ?, description_hash = ?, changed_since_scored = ? WHERE id = ?",
                (description, new, 1 if scored else 0, job_id))
    return scored
