"""Pins the database layer: keys, dates, schema creation, migration, backup and restore."""
from __future__ import annotations

import shutil
import sqlite3

import pytest


@pytest.fixture
def db(data_dir):
    import db
    return db


def test_dedupe_key_ignores_case_spacing_and_punctuation(db):
    assert db.dedupe_key("Acme, Inc.", "Senior AI Engineer", "Remote - India") == "acmeinc|senioraiengineer|remoteindia"
    assert db.dedupe_key("ACME INC", "senior  ai engineer", "remote india") == db.dedupe_key("Acme, Inc.", "Senior AI Engineer", "Remote - India")
    assert db.dedupe_key("Acme", "Engineer", None) == "acme|engineer|"


@pytest.mark.parametrize("value, expected", [
    ("2026-12-01", "2026-12-01 00:00:00"),
    ("2026-12-01 15:30", "2026-12-01 15:30:00"),
    ("2026-12-01T15:30:45", "2026-12-01 15:30:45"),
    (None, None), ("", None),
])
def test_parse_when(db, value, expected):
    assert db.parse_when(value) == expected


def test_parse_when_rejects_other_formats(db):
    with pytest.raises(ValueError):
        db.parse_when("1 Dec 2026")


def test_connect_creates_schema(db):
    con = db.connect()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"jobs", "applications", "status_history", "contacts", "emails", "interviews", "runs", "meta"} <= tables
    columns = {r["name"] for r in con.execute("PRAGMA table_info(jobs)")}
    assert {"pre_score", "location_tier", "dedupe_key", "decision"} <= columns
    con.close()


def test_connect_upgrades_an_older_database(db):
    """A database from before pre_score and location_tier existed gains them and keeps its rows."""
    db.DATA.mkdir(parents=True)
    old = sqlite3.connect(db.DB_PATH)
    old.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL, "
                "location TEXT, remote INTEGER DEFAULT 0, url TEXT, source TEXT, description TEXT, posted_date TEXT, "
                "salary TEXT, match_score INTEGER, match_notes TEXT, decision TEXT NOT NULL DEFAULT 'new', "
                "skip_reason TEXT, dedupe_key TEXT NOT NULL UNIQUE, first_seen TEXT NOT NULL)")
    old.execute("INSERT INTO jobs (company, title, dedupe_key, first_seen) VALUES ('Acme', 'Engineer', 'k', '2026-01-01')")
    old.commit()
    old.close()

    con = db.connect()
    row = con.execute("SELECT company, pre_score, location_tier FROM jobs").fetchone()
    assert (row["company"], row["pre_score"], row["location_tier"]) == ("Acme", None, None)
    con.close()


def test_foreign_keys_are_enforced(db):
    con = db.connect()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO applications (job_id, applied_at, status, status_updated_at) "
                    "VALUES (999, '2026-01-01', 'applied', '2026-01-01')")
    con.close()


def test_backup_and_restore(db):
    assert db.backup() is None                            # nothing to back up yet
    con = db.connect()
    with con:
        con.execute("INSERT INTO jobs (company, title, dedupe_key, first_seen) VALUES ('Acme', 'Engineer', 'k', ?)", (db.now(),))
    con.close()

    copy = db.backup()
    assert copy and db.BACKUPS in __import__("pathlib").Path(copy).parents

    con = db.connect()
    with con:
        con.execute("DELETE FROM jobs")
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    con.close()

    shutil.copyfile(copy, db.DB_PATH)                     # restoring is copying the file back
    con = db.connect()
    assert [r["company"] for r in con.execute("SELECT company FROM jobs")] == ["Acme"]
    con.close()


def test_backup_keeps_only_the_newest_copies(db):
    db.connect().close()
    db.BACKUPS.mkdir(parents=True)
    for year in range(2010, 2016):
        (db.BACKUPS / f"tracker-{year}0101-000000.db").write_bytes(b"old")
    db.backup(keep=3)
    names = sorted(f.name for f in db.BACKUPS.glob("tracker-*.db"))
    assert len(names) == 3
    assert names[:2] == ["tracker-20140101-000000.db", "tracker-20150101-000000.db"]


def test_upgrading_backs_up_first_and_records_the_version(db):
    """A v1 database (no schema_version) is copied before it is changed, then stamped."""
    db.DATA.mkdir(parents=True)
    old = sqlite3.connect(db.DB_PATH)
    old.executescript(db.SCHEMA)
    old.execute("INSERT INTO jobs (company, title, dedupe_key, first_seen, match_notes) "
                "VALUES ('Acme', 'Engineer', 'k', '2026-01-01', 'remote, region not stated - check eligibility')")
    old.execute("INSERT INTO runs (started_at, finished_at) VALUES ('2026-01-01', '2026-01-01')")
    old.commit()
    old.close()

    con = db.connect()
    assert db.schema_version(con) == db.SCHEMA_VERSION
    assert len(list(db.BACKUPS.glob("tracker-*.db"))) == 1
    job = con.execute("SELECT campaign, eligibility, eligibility_reason FROM jobs").fetchone()
    assert tuple(job) == ("default", "check", "remote, region not stated")
    assert tuple(con.execute("SELECT type, status FROM runs").fetchone()) == (None, "finished")
    con.close()

    db.connect().close()                                   # already current: no second backup
    assert len(list(db.BACKUPS.glob("tracker-*.db"))) == 1


def test_a_newer_database_is_refused(db):
    con = db.connect()
    with con:
        con.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    con.close()
    with pytest.raises(RuntimeError, match="newer version"):
        db.connect()
