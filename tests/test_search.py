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
    # same jobs, same order, same pre-scores and notes
    assert helpers.golden_view(added, golden["added"]) == golden["added"]
    assert summary["for_review"] == 0 and all(a["decision"] == "new" for a in added)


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
    assert [dict(a, job_id=None) for a in golden["added"]] == helpers.golden_view(added, golden["added"])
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


# ---------------------------------------------------------------- v2: other personas, review, the log

PERSONAS = helpers.FIXTURES / "personas"


def test_a_java_developer_in_germany_gets_a_sensible_search(data_dir, recorded):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--dry-run", config=PERSONAS / "java_germany")
    assert code == 0 and summary["config_warnings"] == []
    assert len(added) >= 30
    assert set(summary["new_by_location"]) <= {"Remote", "Berlin", "Munich / Hamburg", "Rest of Germany"}
    titles = [a["title"].lower() for a in added]
    assert not any(word in t.split() for t in titles for word in ("manager", "intern", "designer", "sales"))
    assert sum("engineer" in t or "developer" in t or "entwickler" in t for t in titles) >= 0.9 * len(titles)
    assert all("india" not in a["notes"].lower() for a in added)
    remote = [a for a in added if a["tier"] == "Remote"]
    assert remote and all(a["notes"].startswith("remote, ") for a in remote)
    # a wishlist company gets the bonus and says so
    assert any(a["company"] == "Supabase" and "on your wishlist" in a["notes"] for a in added)


def test_a_product_manager_in_the_us_gets_a_sensible_search(data_dir, recorded):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--dry-run", config=PERSONAS / "pm_us")
    assert code == 0
    new = [a for a in added if a["decision"] == "new"]
    assert len(new) >= 30 and all("product" in a["title"].lower() or "program manager" in a["title"].lower() for a in new)
    assert sum("product manager" in a["title"].lower() for a in new[:15]) >= 12       # the best ones are PM roles
    assert not any("engineer" in a["title"].lower().split() for a in new)
    assert set(summary["new_by_location"]) <= {"Remote", "New York", "San Francisco Bay Area", "Other US cities"}
    assert summary["dropped"]["blocklist"] > 0 and not any(a["company"] == "Notion" for a in added)


def test_unmatched_titles_with_a_fitting_description_go_to_review(data_dir, recorded):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, config=PERSONAS / "pm_us")
    review = [a for a in added if a["decision"] == "review"]
    assert 0 < len(review) <= 15 and summary["for_review"] == len(review)
    assert summary["review"] == review and not any(a["decision"] == "review" for a in summary["top"])

    import config, db, matching
    titles = matching.TitleFilter(config.load().search)
    assert all(titles.explain(a["title"])[1] == "unmatched" for a in review)    # never an excluded title
    con = db.connect()
    stored = {r["id"]: r["decision"] for r in con.execute("SELECT id, decision FROM jobs")}
    con.close()
    assert all(stored[a["job_id"]] == "review" for a in review)


def test_review_only_adds_to_the_v1_result(data_dir, recorded, golden, tmp_path):
    """Turning the review list on must not change which jobs are found the normal way."""
    import shutil
    folder = tmp_path / "config"
    shutil.copytree(helpers.CONFIG, folder)
    helpers.run_cli("config", "migrate")
    search_file = folder / "searches" / "default.json"
    profile = json.loads(search_file.read_text(encoding="utf-8"))
    profile["review_min_weight"] = 8
    search_file.write_text(json.dumps(profile), encoding="utf-8")

    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--dry-run", config=folder)
    new = [a for a in added if a["decision"] == "new"]
    assert helpers.golden_view(new, golden["added"]) == [dict(a, job_id=None) for a in golden["added"]]
    assert 0 < summary["for_review"] <= 15


def test_remote_jobs_with_no_stated_region_are_marked_check(data_dir, recorded):
    today, postings = recorded
    helpers.run_search(postings, today)
    import db
    con = db.connect()
    rows = [dict(r) for r in con.execute("SELECT match_notes, eligibility, eligibility_reason, campaign FROM jobs")]
    con.close()
    unclear = [r for r in rows if "region not stated" in (r["match_notes"] or "")]
    assert unclear and all(r["eligibility"] == "check" and r["eligibility_reason"] for r in unclear)
    assert all(r["eligibility"] == "eligible" for r in rows if r not in unclear)
    assert {r["campaign"] for r in rows} == {"default"}


def test_every_discarded_posting_is_logged_with_one_reason(data_dir, recorded, golden):
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today)
    lines = [json.loads(line) for line in open(summary["discard_log"], encoding="utf-8")]
    header, rows = lines[0], lines[1:]
    assert header["discarded"] == len(rows) and header["campaign"] == "default" and len(header["profile_hash"]) == 12
    assert len(rows) == summary["filtered_at_source"] + sum(summary["dropped"].values())
    assert len(rows) + len(added) == len(postings)                 # every posting is either stored or explained

    reasons = {r["reason"] for r in rows}
    assert reasons == {"TITLE_EXCLUDED", "TITLE_UNMATCHED", "LOCATION_INELIGIBLE", "COMPANY_BLOCKLISTED",
                       "POSTING_TOO_OLD", "EXPERIENCE_GAP", "LOW_PRE_SCORE", "DUPLICATE_IN_RUN"}
    excluded = [r for r in rows if r["reason"] == "TITLE_EXCLUDED"]
    assert all(r["term"] for r in excluded)                        # the term that caused it is recorded
    blocked = [r for r in rows if r["reason"] == "COMPANY_BLOCKLISTED"]
    assert len(blocked) == golden["summary"]["dropped"]["blocklist"] and {r["company"] for r in blocked} == {"Okta"}


def test_why_explains_a_missing_job(data_dir, recorded, golden):
    today, postings = recorded
    helpers.run_search(postings, today)

    code, out = helpers.run_cli("search", "--why", "okta")
    assert code == 0 and out["stored"] == [] and out["dropped_total"] > 0
    assert {d["reason"] for d in out["dropped"]} >= {"COMPANY_BLOCKLISTED"}

    kept = golden["added"][0]
    code, out = helpers.run_cli("search", "--why", kept["title"])
    assert any(s["company"] == kept["company"] and s["decision"] == "new" for s in out["stored"])

    code, out = helpers.run_cli("search", "--why", "no such company anywhere")
    assert out["stored"] == [] and out["dropped"] == []


def test_old_search_logs_are_pruned(data_dir, recorded):
    import os, time, db
    logs = db.DATA / "logs"
    logs.mkdir(parents=True)
    old = logs / "search-20200101-000000.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    long_ago = time.time() - 40 * 86400
    os.utime(old, (long_ago, long_ago))
    today, postings = recorded
    helpers.run_search(postings[:50], today)
    assert not old.exists() and len(list(logs.glob("search-*.jsonl"))) == 1


def test_campaigns_use_their_own_search_profile(data_dir, recorded, tmp_path):
    import shutil
    folder = tmp_path / "config"
    shutil.copytree(PERSONAS / "pm_us", folder)
    shutil.copy(PERSONAS / "java_germany" / "searches" / "default.json", folder / "searches" / "engineering.json")
    today, postings = recorded
    code, summary, added = helpers.run_search(postings, today, "--campaign", "engineering", config=folder)
    assert code == 0 and summary["campaign"] == "engineering"
    assert any("engineer" in a["title"].lower() for a in added)
    import db
    con = db.connect()
    assert {r[0] for r in con.execute("SELECT campaign FROM jobs")} == {"engineering"}
    con.close()

    code, _, _ = helpers.run_search(postings, today, "--campaign", "missing", config=folder)
    assert code == "Missing config/searches/missing.json. Copy config/searches/missing.example.json and fill it in."
