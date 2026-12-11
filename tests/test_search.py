"""Runs the real search pipeline over recorded postings and compares it with the v1 result."""
from __future__ import annotations

import json

import pytest

import helpers


@pytest.fixture(scope="module")
def recorded():
    return helpers.load_postings()


@pytest.fixture(scope="module")
def golden():
    return json.loads(helpers.GOLDEN.read_text(encoding="utf-8"))


SUMMARY_KEYS = ("fetched_by_source", "fetched_total", "dropped", "new_jobs", "new_by_location", "errors")


def test_search_matches_the_v1_result(data_dir, recorded, golden):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today)
    assert code == 0
    assert {k: summary[k] for k in SUMMARY_KEYS} == golden["summary"]
    assert added == golden["added"]                       # same jobs, same order, same pre-scores and notes


def test_every_drop_reason_is_exercised(golden):
    """The fixture is only a useful safety net if each filter actually removes something."""
    dropped = golden["summary"]["dropped"]
    for reason in ("title", "location", "blocklist", "too_old", "experience", "low_score", "duplicate_in_run"):
        assert dropped[reason] > 0, reason
    assert len(golden["summary"]["new_by_location"]) == 4  # every location tier receives jobs


def test_stored_rows(data_dir, recorded, golden):
    today, postings = recorded
    helpers.run_search(postings, today)
    import db
    con = db.connect()
    rows = [dict(r) for r in con.execute(
        "SELECT id, company, title, decision, pre_score, location_tier, match_score FROM jobs ORDER BY id")]
    con.close()
    assert len(rows) == golden["summary"]["new_jobs"]
    assert all(r["decision"] == "new" and r["match_score"] is None and r["location_tier"] in (1, 2, 3, 4) for r in rows)
    assert [(r["id"], r["company"], r["pre_score"]) for r in rows] == \
        [(a["job_id"], a["company"], a["pre_score"]) for a in golden["added"]]
    assert not any(r["company"] == "Okta" for r in rows)   # the persona's blocklist


def test_dry_run_stores_nothing(data_dir, recorded, golden):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--dry-run")
    assert code == 0 and summary["dry_run"] is True and summary["new_jobs"] == golden["summary"]["new_jobs"]
    assert [dict(a, job_id=None) for a in golden["added"]] == added
    import db
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    con.close()


def test_running_twice_adds_nothing(data_dir, recorded, golden):
    today, postings = recorded
    helpers.run_search(postings, today)
    code, summary, added = helpers.run_search(postings, today)
    assert code == 0 and summary["new_jobs"] == 0 and added == []
    assert summary["dropped"]["already_in_tracker"] == golden["summary"]["new_jobs"]
    import db
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == golden["summary"]["new_jobs"]
    con.close()


def test_a_failing_source_does_not_stop_the_run(data_dir, recorded, golden):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, failing=("remotive", "lever"))
    assert code == 0
    assert sorted(summary["errors"]) == ["lever:fixture: RuntimeError: lever is down",
                                         "remotive: RuntimeError: remotive is down"]
    assert "lever" not in summary["fetched_by_source"] and "remotive" not in summary["fetched_by_source"]
    survivors = [a for a in golden["added"] if a["source"] not in ("lever", "remotive")]
    assert 0 < len(added) and {a["url"] for a in survivors} <= {a["url"] for a in added}


def test_source_selection(data_dir, recorded):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--sources", "ashby,himalayas")
    assert code == 0 and set(summary["fetched_by_source"]) == {"ashby", "himalayas"}
    assert {a["source"] for a in added} <= {"ashby", "himalayas"}

    code, message, _ = helpers.run_search(postings, today, "--sources", "monster")
    assert code == "Unknown source(s): monster"


def test_missing_config_is_reported(data_dir, recorded, tmp_path):
    today, postings = recorded
    code, _, _ = helpers.run_search(postings, today, config=tmp_path)
    assert code == "Missing config/preferences.json. Copy config/preferences.example.json and fill it in."
