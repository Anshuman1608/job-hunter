"""Pins the tracker command line: what each command stores, refuses and reports."""
from __future__ import annotations

import datetime as dt

import pytest

from helpers import run_cli


@pytest.fixture
def t(data_dir):
    """Runs a tracker command and returns its JSON, failing the test on an error exit."""
    def call(*argv, ok=True):
        code, out = run_cli("tracker", *argv)
        if ok:
            assert code == 0, out
        else:
            assert code == 1 and "error" in out, out
        return out
    return call


def days_ago(n: int) -> str:
    return (dt.date.today() - dt.timedelta(days=n)).isoformat()


def add_job(t, company="Acme", title="AI Engineer", location="Remote", url=None, **extra):
    args = ["add-job", "--company", company, "--title", title, "--location", location,
            "--url", url or f"https://example.com/{company}/{title}".replace(" ", "-")]
    for k, v in extra.items():
        args += [f"--{k.replace('_', '-')}", v]
    return t(*args)["job_id"]


# ---------------------------------------------------------------- jobs

def test_add_job_is_deduplicated(t):
    first = t("add-job", "--company", "Acme", "--title", "AI Engineer", "--location", "Remote",
              "--url", "https://example.com/1")
    assert first == {"job_id": 1, "duplicate": False}

    same_key = t("add-job", "--company", "ACME", "--title", "ai engineer", "--location", "remote",
                 "--url", "https://example.com/other")
    assert same_key["duplicate"] is True and same_key["job_id"] == 1 and same_key["application"] is None

    same_url = t("add-job", "--company", "Acme", "--title", "Something Else", "--url", "https://example.com/1")
    assert same_url["duplicate"] is True and same_url["job_id"] == 1


def test_add_job_reports_the_existing_application(t):
    job = add_job(t)
    t("apply", "--job-id", job)
    again = t("add-job", "--company", "Acme", "--title", "AI Engineer", "--location", "Remote")
    assert again["application"] == {"id": 1, "status": "applied"}


def test_add_job_options(t, tmp_path):
    long_text = tmp_path / "jd.txt"
    long_text.write_text("A long description.", encoding="utf-8")
    job = t("add-job", "--company", "Acme", "--title", "Engineer", "--remote", "--source", "manual",
            "--description-file", long_text, "--score", 82, "--match-notes", "fits", "--shortlist")["job_id"]
    row = t("job", "--job-id", job)
    assert (row["description"], row["match_score"], row["decision"], row["remote"], row["source"]) == \
        ("A long description.", 82, "shortlisted", 1, "manual")
    assert "dedupe_key" not in row


def test_score_and_decide(t):
    job = add_job(t)
    t("score-job", "--job-id", job, "--score", 75, "--match-notes", "good fit")
    t("score-job", "--job-id", job, "--score", 80)                     # notes are kept when none are given
    assert t("job", "--job-id", job)["match_notes"] == "good fit"

    t("decide-job", "--job-id", job, "--decision", "skipped", "--reason", "posting closed")
    assert t("job", "--job-id", job)["skip_reason"] == "posting closed"
    t("decide-job", "--job-id", job, "--decision", "shortlisted")      # the reason is cleared
    row = t("job", "--job-id", job)
    assert (row["decision"], row["skip_reason"]) == ("shortlisted", None)

    assert "No job" in t("score-job", "--job-id", 99, "--score", 1, ok=False)["error"]
    assert "No job" in t("decide-job", "--job-id", 99, "--decision", "new", ok=False)["error"]


def test_decide_is_refused_once_applied(t):
    job = add_job(t)
    t("apply", "--job-id", job)
    assert "already has an application" in t("decide-job", "--job-id", job, "--decision", "skipped", ok=False)["error"]


def test_jobs_filters_and_order(t):
    a = add_job(t, title="A", score=60)
    b = add_job(t, title="B", score=90)
    c = add_job(t, title="C")
    t("decide-job", "--job-id", a, "--decision", "skipped", "--reason", "x")

    assert [j["job_id"] for j in t("jobs")] == [b, a, c]               # best score first, unscored last
    assert [j["job_id"] for j in t("jobs", "--unscored")] == [c]
    assert [j["job_id"] for j in t("jobs", "--min-score", 70)] == [b]
    assert [j["job_id"] for j in t("jobs", "--decision", "skipped")] == [a]
    assert len(t("jobs", "--limit", 1)) == 1


# ---------------------------------------------------------------- applying

def test_apply_records_application_and_history(t):
    job = add_job(t)
    out = t("apply", "--job-id", job, "--method", "greenhouse", "--applied-at", "2026-12-01 09:30",
            "--cover-letter", "data/documents/c.txt", "--screenshot", "data/screenshots/s.png")
    assert (out["app_id"], out["status"], out["applied_at"]) == (1, "applied", "2026-12-01 09:30:00")
    assert t("job", "--job-id", job)["decision"] == "applied"

    app = t("show", "--app-id", 1)
    assert (app["method"], app["cover_letter_file"], app["screenshot_file"]) == \
        ("greenhouse", "data/documents/c.txt", "data/screenshots/s.png")
    assert app["history"] == [{"old_status": None, "new_status": "applied", "changed_at": "2026-12-01 09:30:00",
                               "reason": None, "email_id": None}]


def test_apply_twice_is_refused(t):
    job = add_job(t)
    t("apply", "--job-id", job)
    assert "Already applied" in t("apply", "--job-id", job, ok=False)["error"]
    assert "No job" in t("apply", "--job-id", 99, ok=False)["error"]


def test_failed_apply_can_be_retried(t):
    job = add_job(t)
    failed = t("apply", "--job-id", job, "--status", "apply_failed", "--reason", "captcha")
    assert failed["status"] == "apply_failed"
    assert t("job", "--job-id", job)["decision"] == "new"              # a failure does not mark the job applied
    assert t("stats")["total_applied"] == 0 and t("stats")["apply_failed"] == 1

    retried = t("apply", "--job-id", job, "--method", "manual")
    assert retried["app_id"] == failed["app_id"] and retried["status"] == "applied"
    assert [h["new_status"] for h in t("show", "--app-id", 1)["history"]] == ["apply_failed", "applied"]
    assert t("job", "--job-id", job)["decision"] == "applied"


# ---------------------------------------------------------------- status, notes, next actions

def test_set_status_writes_history(t):
    t("apply", "--job-id", add_job(t), "--applied-at", "2026-12-01")
    out = t("set-status", "--app-id", 1, "--status", "interview", "--reason", "recruiter email", "--when", "2026-12-05")
    assert out["changed"] is True and out["old_status"] == "applied"
    assert t("set-status", "--app-id", 1, "--status", "interview")["changed"] is False

    last = t("show", "--app-id", 1)["history"][-1]
    assert (last["old_status"], last["new_status"], last["reason"], last["changed_at"]) == \
        ("applied", "interview", "recruiter email", "2026-12-05 00:00:00")
    assert "No application" in t("set-status", "--app-id", 9, "--status", "offer", ok=False)["error"]


def test_unknown_status_is_rejected_by_the_parser(t):
    t("apply", "--job-id", add_job(t))
    code, _ = run_cli("tracker", "set-status", "--app-id", 1, "--status", "hired")
    assert code == 2


def test_backward_and_closed_moves_need_force(t):
    t("apply", "--job-id", add_job(t, title="A"))
    t("set-status", "--app-id", 1, "--status", "interview")
    assert "earlier stage" in t("set-status", "--app-id", 1, "--status", "applied", ok=False)["error"]
    assert t("show", "--app-id", 1)["status"] == "interview"            # nothing changed

    t("set-status", "--app-id", 1, "--status", "assessment")           # same stage: allowed either way
    t("set-status", "--app-id", 1, "--status", "rejected")
    assert "closed" in t("set-status", "--app-id", 1, "--status", "offer", ok=False)["error"]

    assert "needs a --reason" in t("set-status", "--app-id", 1, "--status", "offer", "--force", ok=False)["error"]
    out = t("set-status", "--app-id", 1, "--status", "offer", "--force", "--reason", "rejection email was for another role")
    assert out["changed"] is True
    assert t("show", "--app-id", 1)["history"][-1]["reason"] == "[forced] rejection email was for another role"


@pytest.mark.parametrize("old, new, allowed", [
    ("applied", "acknowledged", True), ("applied", "interview", True), ("acknowledged", "offer", True),
    ("assessment", "interview", True), ("interview", "assessment", True), ("offer", "accepted", True),
    ("applied", "rejected", True), ("interview", "withdrawn", True), ("acknowledged", "ghosted", True),
    ("ghosted", "interview", True), ("ghosted", "rejected", True), ("apply_failed", "applied", True),
    ("acknowledged", "applied", False), ("offer", "interview", False), ("rejected", "interview", False),
    ("withdrawn", "applied", False), ("accepted", "rejected", False), ("apply_failed", "interview", False),
    ("applied", "apply_failed", False),
])
def test_status_rules(data_dir, old, new, allowed):
    import db
    assert (db.transition_problem(old, new) is None) is allowed


def test_next_action_and_notes(t):
    t("apply", "--job-id", add_job(t))
    t("set-next", "--app-id", 1, "--action", "Send documents", "--due", "2026-12-20")
    app = t("show", "--app-id", 1)
    assert (app["next_action"], app["next_action_due"]) == ("Send documents", "2026-12-20 00:00:00")
    t("set-next", "--app-id", 1)                                        # an empty action clears it
    app = t("show", "--app-id", 1)
    assert (app["next_action"], app["next_action_due"]) == (None, None)

    t("note", "--app-id", 1, "--text", "first")
    notes = t("note", "--app-id", 1, "--text", "second")["notes"].splitlines()
    today = dt.date.today().isoformat()
    assert notes == [f"[{today}] first", f"[{today}] second"]


# ---------------------------------------------------------------- contacts, emails, interviews

def test_contacts_are_keyed_by_email(t):
    made = t("add-contact", "--email", "Sam@Example.com", "--name", "Sam", "--company", "Acme",
             "--last-contact", "2026-12-05")
    assert made == {"contact_id": 1, "created": True}
    again = t("add-contact", "--email", "sam@example.com", "--phone", "123", "--last-contact", "2026-12-01")
    assert again == {"contact_id": 1, "created": False}

    found = t("find", "--query", "sam")["contacts"][0]
    assert (found["name"], found["email"]) == ("Sam", "sam@example.com")
    assert found["last_contact"] == "2026-12-05 00:00:00"              # an older date does not move it back


def test_emails_are_deduplicated_and_validated(t):
    t("apply", "--job-id", add_job(t))
    contact = t("add-contact", "--email", "sam@example.com")["contact_id"]
    args = ["add-email", "--message-id", "<m1@x>", "--app-id", 1, "--contact-id", contact, "--sender", "Sam",
            "--subject", "Hello", "--received-at", "2026-12-06 10:00", "--category", "interview", "--summary", "s"]
    assert t(*args) == {"email_id": 1, "duplicate": False}
    assert t(*args) == {"email_id": 1, "duplicate": True}

    assert t("show", "--app-id", 1)["emails"][0]["category"] == "interview"
    assert t("find", "--query", "sam")["contacts"][0]["last_contact"] == "2026-12-06 10:00:00"
    assert "Unknown category" in t("add-email", "--message-id", "<m2@x>", "--category", "spam", ok=False)["error"]
    assert "No application" in t("add-email", "--message-id", "<m3@x>", "--app-id", 9, "--category", "other",
                                 ok=False)["error"]


def test_interview_moves_status_only_from_earlier_stages(t):
    t("apply", "--job-id", add_job(t, title="A"))
    out = t("add-interview", "--app-id", 1, "--round", "Technical", "--scheduled-at", "2026-12-18 15:00",
            "--mode", "video", "--link", "https://meet.example/x", "--interviewer", "Sam")
    assert out["status_change"]["status"] == "interview"

    t("interview-outcome", "--interview-id", out["interview_id"], "--outcome", "passed")
    assert t("show", "--app-id", 1)["interviews"][0]["outcome"] == "passed"
    assert "No interview" in t("interview-outcome", "--interview-id", 9, "--outcome", "x", ok=False)["error"]

    t("apply", "--job-id", add_job(t, title="B"))
    t("set-status", "--app-id", 2, "--status", "rejected")
    assert "status_change" not in t("add-interview", "--app-id", 2, "--scheduled-at", "2026-12-19")
    assert t("show", "--app-id", 2)["status"] == "rejected"


# ---------------------------------------------------------------- lists and numbers

def test_list_show_find_companies(t):
    t("apply", "--job-id", add_job(t, company="Acme", title="AI Engineer"), "--applied-at", "2026-11-10")
    t("apply", "--job-id", add_job(t, company="Acme", title="ML Engineer"), "--applied-at", "2026-12-02")
    t("apply", "--job-id", add_job(t, company="Globex", title="Engineer"), "--applied-at", "2026-12-03")
    t("set-status", "--app-id", 3, "--status", "rejected")
    t("add-contact", "--email", "hr@acme.example", "--company", "acme")

    assert [a["app_id"] for a in t("list")] == [3, 2, 1]               # newest first
    assert [a["app_id"] for a in t("list", "--month", "2026-12")] == [3, 2]
    assert [a["app_id"] for a in t("list", "--status", "rejected")] == [3]
    assert [a["app_id"] for a in t("list", "--company", "acm")] == [2, 1]

    assert [c["email"] for c in t("show", "--app-id", 1)["contacts"]] == ["hr@acme.example"]
    found = t("find", "--query", "globex")
    assert [a["app_id"] for a in found["applications"]] == [3] and found["contacts"] == []

    companies = {c["company"]: c for c in t("companies")}
    assert companies["Acme"]["applications"] == 2 and companies["Globex"]["first_applied"] == "2026-12-03 00:00:00"
    assert "No application" in t("show", "--app-id", 9, ok=False)["error"]


def test_stats_count_what_was_reached_not_only_the_current_status(t):
    for title in ("A", "B", "C", "D"):
        t("apply", "--job-id", add_job(t, title=title, source="greenhouse"), "--applied-at", "2026-12-01")
    t("apply", "--job-id", add_job(t, title="E"), "--status", "apply_failed", "--reason", "x")
    t("set-status", "--app-id", 1, "--status", "interview")
    t("set-status", "--app-id", 1, "--status", "rejected")             # was interviewed, then rejected
    t("set-status", "--app-id", 2, "--status", "acknowledged")
    t("set-status", "--app-id", 3, "--status", "offer")

    s = t("stats")
    assert s["total_applied"] == 4 and s["apply_failed"] == 1          # failures are not applications
    assert s["awaiting_reply"] == 2                                    # applied + acknowledged
    assert (s["responded"], s["response_rate_pct"]) == (2, 50.0)       # an acknowledgement is not a reply
    assert (s["interviewed"], s["interview_rate_pct"]) == (2, 50.0)    # the rejected one still counts
    assert s["offers"] == 1
    assert s["by_status"] == {"applied": 1, "acknowledged": 1, "offer": 1, "rejected": 1}
    assert s["by_month"] == {"2026-12": 4}
    assert s["by_source"]["greenhouse"] == {"applied": 4, "responded": 2}
    assert s["jobs_seen"] == 5 and s["jobs_skipped"] == 0


def test_due_lists_and_ghosting(t):
    t("apply", "--job-id", add_job(t, title="Fresh"), "--applied-at", days_ago(2))
    t("apply", "--job-id", add_job(t, title="Quiet"), "--applied-at", days_ago(10))
    t("apply", "--job-id", add_job(t, title="Silent"), "--applied-at", days_ago(45))
    t("apply", "--job-id", add_job(t, title="Talking"), "--applied-at", days_ago(45))
    t("add-interview", "--app-id", 4, "--scheduled-at", (dt.date.today() + dt.timedelta(days=3)).isoformat())
    t("set-next", "--app-id", 1, "--action", "Send portfolio", "--due", days_ago(1))

    due = t("due")
    assert [a["app_id"] for a in due["followups_due"]] == [2]
    assert [a["app_id"] for a in due["ghost_candidates"]] == [3]
    assert [i["app_id"] for i in due["upcoming_interviews"]] == [4]
    assert [(a["app_id"], a["overdue"]) for a in due["next_actions"]] == [(1, True)]
    assert due["followups_due"][0]["days_idle"] == 10

    assert due["thresholds"] == {"followup_after_days": 7, "ghosted_after_days": 30}

    custom = t("due", "--followup-days", 2, "--ghost-days", 11)        # flags override
    assert [a["app_id"] for a in custom["followups_due"]] == [1, 2]   # newest application first
    assert [a["app_id"] for a in custom["ghost_candidates"]] == [3]

    marked = t("due", "--mark-ghosted")["marked_ghosted"]
    assert [(m["app_id"], m["status"]) for m in marked] == [(3, "ghosted")]
    assert t("show", "--app-id", 3)["history"][-1]["reason"] == "no reply in 45 days"
    assert t("due")["ghost_candidates"] == []

    t("add-interview", "--app-id", 3, "--scheduled-at", days_ago(-1))  # a late reply revives a ghosted one
    assert t("show", "--app-id", 3)["status"] == "interview"


def test_meta_and_runs(t):
    assert t("meta", "--key", "last_gmail_sync") == {"last_gmail_sync": None}
    assert t("meta", "--key", "last_gmail_sync", "--value", "2026-12-01") == {"last_gmail_sync": "2026-12-01"}
    assert t("meta", "--key", "last_gmail_sync", "--value", "2026-12-02") == {"last_gmail_sync": "2026-12-02"}
    assert t("log-run", "--started-at", "2026-12-01 09:00", "--jobs-found", 12, "--jobs-applied", 2) == {"run_id": 1}
    assert t("init")["ok"] is True
    assert t("backup")["backup"].endswith(".db")


# ---------------------------------------------------------------- v2: config-driven behaviour

@pytest.fixture
def with_config(tmp_path):
    """Writes a preferences.json into the test's config folder."""
    import json

    def write(**prefs):
        folder = tmp_path / "config"
        folder.mkdir(exist_ok=True)
        base = {"config_version": 2, "locations": {"tiers": []}, "home": {"country": "India", "work_regions": ["india"]}}
        (folder / "preferences.json").write_text(json.dumps({**base, **prefs}), encoding="utf-8")
    return write


def test_due_uses_the_thresholds_in_preferences(t, with_config):
    """v1 ignored them here, so the run and the dashboard could disagree about what is ghosted."""
    with_config(followup_after_days=3, ghosted_after_days=12)
    t("apply", "--job-id", add_job(t, title="A"), "--applied-at", days_ago(5))
    t("apply", "--job-id", add_job(t, title="B"), "--applied-at", days_ago(20))
    due = t("due")
    assert due["thresholds"] == {"followup_after_days": 3, "ghosted_after_days": 12}
    assert [a["app_id"] for a in due["followups_due"]] == [1]
    assert [a["app_id"] for a in due["ghost_candidates"]] == [2]


def test_applications_per_run_are_capped_in_code(t, with_config):
    with_config(max_applications_per_run=2)
    run = t("run-start", "--type", "full")["run_id"]
    for title in ("A", "B", "C", "D", "E"):
        add_job(t, title=title)
    t("apply", "--job-id", 1)
    t("apply", "--job-id", 2)
    refused = t("apply", "--job-id", 3, ok=False)["error"]
    assert f"run {run}" in refused and "max_applications_per_run is 2" in refused
    assert t("job", "--job-id", 3)["decision"] == "new"

    # not limited: a failed attempt, something the user did themselves, something dated another day
    t("apply", "--job-id", 3, "--status", "apply_failed", "--reason", "captcha")
    t("apply", "--job-id", 4, "--method", "manual")
    t("apply", "--job-id", 5, "--applied-at", days_ago(1))
    # and the user can ask for more
    assert t("apply", "--job-id", 3, "--override-cap")["status"] == "applied"


def test_cap_applies_without_a_started_run(t, with_config):
    with_config(max_applications_per_run=1)
    add_job(t, title="A"); add_job(t, title="B")
    t("apply", "--job-id", 1)
    assert "the last six hours" in t("apply", "--job-id", 2, ok=False)["error"]


def test_runs_have_a_start_and_interrupted_runs_are_reported(t):
    first = t("run-start", "--type", "search")
    assert first == {"run_id": 1, "type": "search", "interrupted_runs": []}

    second = t("run-start")                                            # the first was never ended
    assert [r["run_id"] for r in second["interrupted_runs"]] == [1] and second["type"] == "full"

    assert t("run-end", "--jobs-found", 12, "--jobs-applied", 2) == {"run_id": 2, "status": "finished"}
    runs = {r["run_id"]: r for r in t("runs")}
    assert (runs[1]["status"], runs[2]["status"], runs[2]["jobs_found"]) == ("interrupted", "finished", 12)
    assert "No run in progress" in t("run-end", ok=False)["error"]

    t("run-start", "--type", "check")
    assert t("log-run", "--emails-processed", 4) == {"run_id": 3}      # log-run ends the open run
    assert t("runs")[0]["status"] == "finished" and t("runs")[0]["emails_processed"] == 4


def test_eligibility_is_separate_from_the_score(t):
    job = add_job(t)
    assert t("job", "--job-id", job)["eligibility"] == "eligible"
    assert "needs an --eligibility-reason" in t("score-job", "--job-id", job, "--score", 91,
                                                 "--eligibility", "ineligible", ok=False)["error"]
    out = t("score-job", "--job-id", job, "--score", 91, "--eligibility", "ineligible",
            "--eligibility-reason", "US work authorisation required")
    assert (out["match_score"], out["eligibility"]) == (91, "ineligible")

    refused = t("decide-job", "--job-id", job, "--decision", "shortlisted", ok=False)["error"]
    assert "ineligible" in refused and "US work authorisation required" in refused
    t("decide-job", "--job-id", job, "--decision", "skipped", "--reason", "not eligible")

    t("score-job", "--job-id", job, "--score", 91)                     # a re-score leaves eligibility alone
    assert t("job", "--job-id", job)["eligibility"] == "ineligible"
    t("score-job", "--job-id", job, "--score", 91, "--eligibility", "eligible")
    t("decide-job", "--job-id", job, "--decision", "shortlisted")
    assert t("jobs", "--decision", "shortlisted")[0]["eligibility"] == "eligible"


def test_review_decision(t):
    job = add_job(t)
    t("decide-job", "--job-id", job, "--decision", "review")
    assert [j["job_id"] for j in t("jobs", "--decision", "review")] == [job]
    assert t("jobs", "--campaign", "default")[0]["campaign"] == "default"
