"""LinkedIn and Naukri: search pages built from the user's config, cards read from them, and the gate."""
from __future__ import annotations

import datetime as dt
import importlib
import json
import re
from pathlib import Path

import pytest

from helpers import run_cli

ROOT = Path(__file__).resolve().parent.parent
TODAY = dt.date(2026, 12, 15)

PROFILE = {
    "config_version": 2, "name": "Asha Rao", "experience_years": 5,
    "current_title": "Data Engineer", "target_roles": ["Senior Data Engineer", "Analytics Engineer"],
    "skills": ["Python", "SQL", "Spark", "Airflow"],
}


@pytest.fixture
def india(data_dir, tmp_path):
    """A data engineer in India with LinkedIn and Naukri switched on by default."""
    folder = tmp_path / "config"
    folder.mkdir()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "resume.txt").write_text("Asha Rao. Data Engineer, 5 years. Python, SQL, Spark, Airflow.",
                                         encoding="utf-8")
    (folder / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    code, out = run_cli("onboard", "preferences", "--country", "India", "--city", "Bengaluru=bengaluru,bangalore",
                        "--city", "Pune", "--max-age-days", "14")
    assert code == 0, out
    code, out = run_cli("onboard", "search", "--preset", "data-engineering", "--want", "Senior Data Engineer")
    assert code == 0, out
    return folder


def cli(*argv, ok=True):
    code, out = run_cli("site_search", *argv)
    assert (code == 0) if ok else (code == 1 and "error" in out), out
    return out


def linkedin_card(n, title="Senior Data Engineer", company="Acme Analytics", where="Bengaluru, Karnataka, India",
                  **extra):
    return {"job_id": str(4000000000 + n), "url": f"https://www.linkedin.com/jobs/view/{4000000000 + n}/?refId=abc",
            "title": title, "company": company, "location": where, "posted": "2 days ago",
            "easy_apply": True, **extra}


def naukri_card(n, title="Data Engineer", company="Bharat Data", where="Pune", **extra):
    return {"url": f"https://www.naukri.com/job-listings-data-engineer-bharat-data-pune-4-to-8-years-{151225000000 + n}"
                   "?src=jobsearchDesk", "title": title, "company": company, "location": where,
            "experience": "4-8 Yrs", "salary": "18-25 Lacs PA", "posted": "1 Day Ago",
            "skills": ["Spark", "Airflow", "SQL"], "description": "Build batch and streaming pipelines.", **extra}


# ---------------------------------------------------------------- setup

def test_india_gets_naukri_and_linkedin_by_default(india):
    prefs = json.loads((india / "preferences.json").read_text(encoding="utf-8"))
    assert prefs["sites"] == {"linkedin": "assisted", "naukri": "approve"}
    search = json.loads((india / "searches" / "default.json").read_text(encoding="utf-8"))
    assert search["site_queries"][0] == "Senior Data Engineer" and "Analytics Engineer" in search["site_queries"]


def test_other_countries_get_linkedin_only_and_sites_can_be_changed(data_dir, tmp_path):
    (tmp_path / "config").mkdir()
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin",
                        "--site", "linkedin=off", "--site", "naukri=assisted")
    assert code == 0, out
    prefs = json.loads((tmp_path / "config" / "preferences.json").read_text(encoding="utf-8"))
    assert prefs["sites"] == {"linkedin": "off", "naukri": "assisted"}
    code, out = run_cli("onboard", "site", "--site", "linkedin", "--mode", "approve")
    assert code == 0 and out["sites"]["linkedin"] == "approve"
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin",
                        "--site", "linkedin=sometimes", "--force")
    assert code == 1 and "mode" in out["error"]


def test_a_wrong_site_mode_is_a_config_error(india):
    path = india / "preferences.json"
    prefs = json.loads(path.read_text(encoding="utf-8"))
    prefs["sites"]["naukri"] = "auto"
    path.write_text(json.dumps(prefs), encoding="utf-8")
    code, out = run_cli("config", "validate")
    assert any(e["key"] == "sites.naukri" for e in out["errors"]), out


# ---------------------------------------------------------------- the plan

def test_plan_builds_search_pages_from_the_users_own_config(india):
    plan = cli("plan")
    by_site = {s["site"]: s for s in plan["sites"]}
    assert set(by_site) == {"linkedin", "naukri"} and by_site["linkedin"]["mode"] == "assisted"
    li = [p["url"] for p in by_site["linkedin"]["pages"]]
    assert all(u.startswith("https://www.linkedin.com/jobs/search/?") for u in li)
    assert any("keywords=Senior%20Data%20Engineer" in u and "f_WT=2" in u and "location=India" in u for u in li)
    assert any("location=Bengaluru" in u for u in li)
    assert all("f_TPR=r1209600" in u and "f_E=3%2C4" in u for u in li)          # 14 days, 5 years' experience
    nk = [p["url"] for p in by_site["naukri"]["pages"]]
    assert "https://www.naukri.com/senior-data-engineer-jobs-in-bengaluru?k=Senior+Data+Engineer&l=Bengaluru" \
           "&experience=5&jobAge=15" in nk
    assert any(u.startswith("https://www.naukri.com/senior-data-engineer-jobs?") and "wfhType=2" in u for u in nk)
    assert "Asha" not in json.dumps(plan)                     # no personal details go into a search address


def test_plan_respects_sites_that_are_off_or_missing(india):
    run_cli("onboard", "site", "--site", "naukri", "--mode", "off")
    assert [s["site"] for s in cli("plan")["sites"]] == ["linkedin"]
    assert "turned off" in cli("plan", "--site", "naukri", ok=False)["error"]
    run_cli("onboard", "site", "--site", "linkedin", "--mode", "off")
    assert cli("plan")["sites"] == []


def test_queries_fall_back_to_the_wanted_titles():
    sites = importlib.import_module("sources.sites")
    cfg = type("C", (), {})()
    cfg.profile = {}
    cfg.search = {"titles": {"strong": ["ai", "ml", "machine learning", "computer vision"], "related": []}}
    assert sites.queries(cfg) == ["machine learning", "computer vision"]
    cfg.search["site_queries"] = ["ML Engineer"]
    assert sites.queries(cfg) == ["ML Engineer"]


# ---------------------------------------------------------------- cards

def test_cards_become_postings_with_one_address_each():
    sites = importlib.import_module("sources.sites")
    li = sites.normalize("linkedin", linkedin_card(1, where="India (Remote)"), TODAY)
    assert li["url"] == "https://www.linkedin.com/jobs/view/4000000001/" and li["remote"] and li["source"] == "linkedin"
    assert li["posted"] == "2026-12-13" and "Easy Apply" in li["description"]
    nk = sites.normalize("naukri", naukri_card(1), TODAY)
    assert nk["url"] == "https://www.naukri.com/job-listings-data-engineer-bharat-data-pune-4-to-8-years-151225000001"
    assert "Experience: 4-8 Yrs" in nk["description"] and nk["salary"] == "18-25 Lacs PA" and nk["posted"] == "2026-12-14"
    # a link to some other site, or a card with no company, is not a posting
    assert sites.normalize("linkedin", {**linkedin_card(2), "url": "https://evil.example/jobs/view/4000000002"}) is None
    assert sites.normalize("naukri", {**naukri_card(3), "company": ""}) is None
    assert sites.canonical_url("linkedin", "/jobs/view/senior-data-engineer-at-acme-4012345678?trk=x") == \
        "https://www.linkedin.com/jobs/view/4012345678/"
    assert sites.canonical_url("linkedin", "https://www.linkedin.com/jobs/search/?currentJobId=4012345678") == \
        "https://www.linkedin.com/jobs/view/4012345678/"


@pytest.mark.parametrize("text,expected", [
    ("Just now", "2026-12-15"), ("3 hours ago", "2026-12-15"), ("1 Day Ago", "2026-12-14"),
    ("2 weeks ago", "2026-12-01"), ("30+ Days Ago", "2026-11-15"), ("2026-12-10", "2026-12-10"), ("", None),
    ("Reposted", None),
])
def test_relative_dates(text, expected):
    assert importlib.import_module("sources.sites").relative_date(text, TODAY) == expected


def test_import_filters_and_stores_like_the_feed_search(india, data_dir):
    cards = [linkedin_card(1), linkedin_card(1),                                  # the same job twice on a page
             linkedin_card(2, title="Sales Manager"),                             # an excluded title
             linkedin_card(3, where="London, England, United Kingdom"),           # outside every location
             linkedin_card(4, company="Acme Analytics", title="Data Engineer", already_applied=True),
             {"title": "No link", "company": "X"}]
    path = data_dir / "inbox" / "linkedin-1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"result": cards}), encoding="utf-8")
    out = cli("import", "--site", "linkedin", "--file", path)
    assert out["new_jobs"] == 1 and out["unreadable"] == 1
    assert out["dropped"]["title"] == 1 and out["dropped"]["location"] == 1
    assert out["already_applied_on_site"][0]["title"] == "Data Engineer"
    job = run_cli("tracker", "job", "--job-id", out["added"][0]["job_id"])[1]
    assert job["source"] == "linkedin" and job["campaign"] == "default" and job["pre_score"] > 0
    assert job["decision"] == "new" and job["location_tier"] == 2

    again = cli("import", "--site", "linkedin", "--file", path)
    assert again["new_jobs"] == 0 and again["dropped"]["already_in_tracker"] == 1

    log = Path(out["discard_log"]).read_text(encoding="utf-8").splitlines()
    reasons = {json.loads(line)["reason"] for line in log[1:]}
    assert {"TITLE_EXCLUDED", "LOCATION_INELIGIBLE", "ALREADY_APPLIED_ON_SITE"} <= reasons


def test_import_of_naukri_cards_and_old_postings(india, data_dir):
    path = data_dir / "naukri.json"
    path.write_text(json.dumps([naukri_card(1), naukri_card(2, posted="30+ Days Ago")]), encoding="utf-8")
    out = importlib.import_module("site_search").import_cards(
        "naukri", json.loads(path.read_text(encoding="utf-8")),
        importlib.import_module("config").load(), today=TODAY)
    assert out["new_jobs"] == 1 and out["dropped"]["too_old"] == 1


def test_import_refuses_a_site_that_is_off_and_an_empty_file(india, data_dir):
    path = data_dir / "empty.json"
    path.write_text("[]", encoding="utf-8")
    assert "No job cards" in cli("import", "--site", "linkedin", "--file", path, ok=False)["error"]
    run_cli("onboard", "site", "--site", "linkedin", "--mode", "off")
    path.write_text(json.dumps([linkedin_card(1)]), encoding="utf-8")
    assert "turned off" in cli("import", "--site", "linkedin", "--file", path, ok=False)["error"]


def test_describe_stores_the_full_posting(india, data_dir):
    path = data_dir / "cards.json"
    path.write_text(json.dumps([naukri_card(5)]), encoding="utf-8")
    job_id = cli("import", "--site", "naukri", "--file", path)["added"][0]["job_id"]
    page = data_dir / "job.json"
    page.write_text(json.dumps({"title": "Data Engineer", "description": "We are hiring a data engineer. " * 10,
                                "apply_buttons": ["Apply"]}), encoding="utf-8")
    out = cli("describe", "--job-id", job_id, "--file", page)
    assert out["warnings"] == [] and out["apply_buttons"] == ["Apply"]
    stored = run_cli("tracker", "job", "--job-id", job_id)[1]["description"]
    assert stored.startswith("Experience: 4-8 Yrs") and "We are hiring" in stored

    page.write_text(json.dumps({"title": "Chef", "description": "Cook things. " * 20}), encoding="utf-8")
    assert "differs" in cli("describe", "--job-id", job_id, "--file", page)["warnings"][0]
    page.write_text(json.dumps({"description": "short"}), encoding="utf-8")
    assert "almost no description" in cli("describe", "--job-id", job_id, "--file", page, ok=False)["error"]


def test_extractors_only_read_the_page():
    gate = importlib.import_module("gate")
    sites = importlib.import_module("sources.sites")
    for site in sites.SITES:
        for kind in ("search", "job"):
            code = sites.extractor(site, kind)
            assert code.lstrip().startswith("() =>"), (site, kind)
            assert not gate.ACTING_CODE.search(code), (site, kind)
            assert gate.decide("mcp__playwright__browser_evaluate", {"function": code}) is None
    assert cli("extractor", "--site", "naukri").startswith("() =>")


# ---------------------------------------------------------------- the gate on these sites

@pytest.fixture
def tracker(india):
    def call(*argv, ok=True):
        code, out = run_cli("tracker", *argv)
        assert (code == 0) if ok else (code == 1 and "error" in out), out
        return out
    return call


def naukri_job(t, n=1):
    return t("add-job", "--company", f"Bharat Data {n}", "--title", "Data Engineer", "--location", "Pune",
             "--url", naukri_card(n)["url"].split("?")[0], "--source", "naukri")["job_id"]


def click(label):
    return importlib.import_module("gate").decide("mcp__playwright__browser_click", {"element": label, "ref": "e12"})


def test_one_click_apply_on_naukri_needs_approval(tracker):
    job = naukri_job(tracker)
    assert click("Apply") == ("deny", click("Apply")[1])                 # no attempt: refused
    out = tracker("prepare-apply", "--job-id", job)
    assert out["site_mode"] == "approve" and "Apply button itself" in out["submit"]
    decision, reason = click("Apply")
    assert decision == "ask" and "Bharat Data 1" in reason and "applies at once" in reason
    assert click("Apply on company site") is None                        # only leads elsewhere


def test_assisted_and_off_sites(tracker, india):
    run_cli("onboard", "site", "--site", "naukri", "--mode", "assisted")
    job = naukri_job(tracker, 2)
    tracker("prepare-apply", "--job-id", job)
    decision, reason = click("Apply")
    assert decision == "deny" and "assisted" in reason

    run_cli("onboard", "site", "--site", "naukri", "--mode", "off")
    assert "turned off" in tracker("prepare-apply", "--job-id", naukri_job(tracker, 3), ok=False)["error"]


def test_linkedin_easy_apply_opens_then_submit_is_the_users(tracker):
    job = tracker("add-job", "--company", "Acme", "--title", "Data Engineer", "--location", "Bengaluru",
                  "--url", "https://www.linkedin.com/jobs/view/4000000009/", "--source", "linkedin")["job_id"]
    tracker("prepare-apply", "--job-id", job)
    assert click("Easy Apply to Data Engineer at Acme") is None          # opens the form
    assert click("Next") is None
    decision, reason = click("Submit application")
    assert decision == "deny" and "linkedin is an assisted site" in reason


def test_a_listing_that_applies_on_the_company_site(tracker):
    job = tracker("add-job", "--company", "Acme", "--title", "Data Engineer", "--location", "Bengaluru",
                  "--url", "https://www.linkedin.com/jobs/view/4000000010/", "--source", "linkedin")["job_id"]
    attempt = tracker("prepare-apply", "--job-id", job)["attempt_id"]
    moved = tracker("attempt-form", "--attempt-id", attempt, "--url", "https://boards.greenhouse.io/acme/jobs/1")
    assert moved["domain"] == "boards.greenhouse.io" and "approval prompt" in moved["submit"]
    assert click("Apply for this job") is None                            # opens the company's form
    assert click("Submit application")[0] == "ask"
    assert "http(s)" in tracker("attempt-form", "--attempt-id", attempt, "--url", "javascript:alert(1)", ok=False)["error"]


def test_approved_is_a_decision_the_tracker_accepts(tracker):
    job = naukri_job(tracker, 7)
    assert tracker("decide-job", "--job-id", job, "--decision", "approved")["decision"] == "approved"
    assert [j["job_id"] for j in tracker("jobs", "--decision", "approved")] == [job]
