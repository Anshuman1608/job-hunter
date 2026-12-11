"""The submission gate: prepare-apply's checks, the hook's decisions, and the files that install it."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import run_cli

ROOT = Path(__file__).resolve().parent.parent
CLICK = "mcp__playwright__browser_click"


@pytest.fixture
def t(data_dir, tmp_path):
    """Tracker commands against a fresh database, with a small preferences file in place."""
    (tmp_path / "config").mkdir()
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin",
                        "--block", "Initech", "--max-per-run", "2")
    assert code == 0, out

    def call(*argv, ok=True):
        code, out = run_cli("tracker", *argv)
        assert (code == 0) if ok else (code == 1 and "error" in out), out
        return out
    return call


def add_job(t, company="Acme", title="Backend Engineer", url=None):
    return t("add-job", "--company", company, "--title", title, "--location", "Berlin",
             "--url", url or f"https://boards.greenhouse.io/{company.lower()}/jobs/{abs(hash(title)) % 10**6}")["job_id"]


def decide(tool, **tool_input):
    gate = importlib.import_module("gate")
    return gate.decide(tool if tool.startswith("mcp__") else f"mcp__playwright__{tool}", tool_input)


def attempts():
    con = importlib.import_module("db").connect()
    try:
        return [dict(r) for r in con.execute("SELECT * FROM submission_attempts ORDER BY id")]
    finally:
        con.close()


# ---------------------------------------------------------------- prepare-apply

def test_prepare_apply_opens_an_attempt(t):
    job = add_job(t)
    out = t("prepare-apply", "--job-id", job)
    assert out["attempt_id"] == 1 and out["company"] == "Acme" and "approval prompt" in out["submit"]
    row = attempts()[0]
    assert row["status"] == "prepared" and row["domain"] == "boards.greenhouse.io" and row["expires_at"] > row["created_at"]

    other = add_job(t, title="Platform Engineer")
    assert t("prepare-apply", "--job-id", other)["attempt_id"] == 2
    assert [a["status"] for a in attempts()] == ["cancelled", "prepared"]        # one application at a time


def test_prepare_apply_refuses_each_failing_case(t):
    applied = add_job(t, title="Applied")
    t("apply", "--job-id", applied, "--method", "manual")
    assert "already applied" in t("prepare-apply", "--job-id", applied, ok=False)["error"]

    blocked = add_job(t, company="Initech")
    assert "blocklist" in t("prepare-apply", "--job-id", blocked, ok=False)["error"]

    skipped = add_job(t, title="Skipped")
    t("decide-job", "--job-id", skipped, "--decision", "skipped", "--reason", "posting closed")
    assert "posting closed" in t("prepare-apply", "--job-id", skipped, ok=False)["error"]

    barred = add_job(t, title="Barred")
    t("score-job", "--job-id", barred, "--score", "90", "--eligibility", "ineligible",
      "--eligibility-reason", "needs US work authorisation")
    assert "US work authorisation" in t("prepare-apply", "--job-id", barred, ok=False)["error"]

    assert "No job" in t("prepare-apply", "--job-id", 999, ok=False)["error"]
    assert attempts() == []                                       # a failed check leaves no attempt


def test_prepare_apply_respects_the_run_cap_and_scheduled_runs(t):
    jobs = [add_job(t, title=f"Role {i}") for i in range(4)]
    t("run-start", "--type", "apply")
    for job in jobs[:2]:
        attempt = t("prepare-apply", "--job-id", job)["attempt_id"]
        t("apply", "--attempt-id", attempt, "--method", "greenhouse")
    assert "max_applications_per_run is 2" in t("prepare-apply", "--job-id", jobs[2], ok=False)["error"]
    assert t("prepare-apply", "--job-id", jobs[2], "--override-cap")["attempt_id"] == 3
    t("run-end")

    t("run-start", "--type", "scheduled")
    assert "scheduled run never applies" in t("prepare-apply", "--job-id", jobs[3], "--override-cap", ok=False)["error"]


def test_apply_closes_the_attempt_and_flags_a_record_without_one(t):
    first, second, third = (add_job(t, title=x) for x in ("One", "Two", "Three"))
    attempt = t("prepare-apply", "--job-id", first)["attempt_id"]
    out = t("apply", "--attempt-id", attempt, "--method", "greenhouse")
    assert out["job_id"] == first and out["status"] == "applied" and "warning" not in out
    assert attempts()[0]["status"] == "used"
    assert "already recorded" in t("apply", "--attempt-id", attempt, ok=False)["error"]

    out = t("apply", "--job-id", second, "--method", "lever")                  # the truth is still recorded
    assert out["status"] == "applied" and "prepare-apply" in out["warning"]
    assert "warning" not in t("apply", "--job-id", third, "--method", "manual")

    fourth = add_job(t, title="Four")
    attempt = t("prepare-apply", "--job-id", fourth, "--override-cap")["attempt_id"]
    assert "is for job" in t("apply", "--attempt-id", attempt, "--job-id", first, ok=False)["error"]
    t("apply", "--attempt-id", attempt, "--status", "apply_failed", "--reason", "captcha")
    assert attempts()[-1]["status"] == "cancelled" and attempts()[-1]["note"] == "captcha"
    assert "Give --attempt-id" in t("apply", ok=False)["error"]


def test_an_attempt_can_be_cancelled(t):
    attempt = t("prepare-apply", "--job-id", add_job(t))["attempt_id"]
    assert t("cancel-attempt", "--attempt-id", attempt, "--reason", "user said no")["status"] == "cancelled"
    assert decide("browser_click", element="Submit application", target="e9")[0] == "deny"


# ---------------------------------------------------------------- the hook's decisions

def test_ordinary_actions_are_left_alone(t):
    for element in ("First name text box", "Next", "Continue", "Upload resume", "Apply filters", "Country dropdown",
                    "Save and continue", "Applied jobs tab", "How to apply"):
        assert decide("browser_click", element=element, target="e3") is None, element
    assert decide("browser_press_key", key="Enter") is None            # searching a job board
    assert decide("browser_type", element="Search", target="e1", text="python", submit=True) is None
    assert decide("browser_fill_form", fields=[]) is None
    assert decide("browser_snapshot") is None
    assert decide("browser_evaluate", function="() => document.title") is None
    assert decide("Bash", command="rm -rf /") is None                   # not a browser tool: not this gate's business


@pytest.mark.parametrize("element", ["Submit application", "Submit", "SUBMIT APPLICATION button", "Send application",
                                     "Complete application", "Send my application", "Apply", "Apply now"])
def test_a_submit_click_with_no_prepared_attempt_is_denied(t, element):
    add_job(t)
    decision, reason = decide("browser_click", element=element, target="e12")
    assert decision == "deny" and "prepare-apply" in reason


def test_a_submit_click_with_an_attempt_asks_the_user_by_name(t):
    t("prepare-apply", "--job-id", add_job(t, company="Acme", title="Backend Engineer"))
    decision, reason = decide("browser_click", element="Submit application", target="e12")
    assert decision == "ask" and "Acme" in reason and "Backend Engineer" in reason and "attempt 1" in reason
    assert decide("browser_click", target='button:has-text("Submit")')[0] == "ask"       # label in the selector
    row = attempts()[0]
    assert row["prompts"] == 2 and row["prompted_at"] and row["status"] == "prepared"   # asking is not approving


def test_the_first_apply_click_opens_the_form_and_later_ones_ask(t):
    t("prepare-apply", "--job-id", add_job(t))
    assert decide("browser_click", element="Apply for this job", target="e4") is None
    assert attempts()[0]["opened_at"]
    assert decide("browser_click", element="Apply", target="e40")[0] == "ask"


def test_enter_and_page_code_are_gated_while_an_application_is_prepared(t):
    job = add_job(t)
    assert decide("browser_evaluate", function="() => document.querySelector('form').submit()")[0] == "deny"
    assert decide("browser_run_code_unsafe", code="async (page) => { await page.getByRole('button').click(); }")[0] == "deny"
    assert decide("browser_run_code_unsafe", filename="x.js")[0] == "ask"
    t("prepare-apply", "--job-id", job)
    assert decide("browser_press_key", key="Enter")[0] == "ask"
    assert decide("browser_press_key", key="Tab") is None
    assert decide("browser_type", element="Phone", target="e7", text="123", submit=True)[0] == "ask"
    assert decide("browser_type", element="Phone", target="e7", text="123") is None
    assert decide("browser_evaluate", function="() => document.forms[0].requestSubmit()")[0] == "ask"
    assert decide("browser_evaluate", function="() => document.querySelectorAll('input').length") is None


def test_an_undescribed_click_is_refused_while_an_application_is_prepared(t):
    job = add_job(t)
    assert decide("browser_click", target="e12") is None
    t("prepare-apply", "--job-id", job)
    decision, reason = decide("browser_click", target="e12")
    assert decision == "deny" and "element" in reason


def test_an_expired_attempt_no_longer_counts(t):
    t("prepare-apply", "--job-id", add_job(t))
    db = importlib.import_module("db")
    con = db.connect()
    with con:
        con.execute("UPDATE submission_attempts SET expires_at = '2020-01-01 00:00:00'")
    con.close()
    assert decide("browser_click", element="Submit application", target="e1")[0] == "deny"


def test_assisted_sites_and_scheduled_runs_never_submit(t, tmp_path):
    job = add_job(t, company="Globex", url="https://www.linkedin.com/jobs/view/123")
    out = t("prepare-apply", "--job-id", job)
    assert "the user clicks" in out["submit"]
    decision, reason = decide("browser_click", element="Submit application", target="e1")
    assert decision == "deny" and "assisted site" in reason
    assert decide("browser_click", element="Easy Apply", target="e2") is None            # opening the form is fine

    t("cancel-attempt", "--attempt-id", 1)
    t("prepare-apply", "--job-id", add_job(t))
    t("run-start", "--type", "scheduled")
    assert decide("browser_click", element="Submit application", target="e1") == \
        ("deny", "A scheduled run never submits an application.")


def test_submit_words_for_other_languages_come_from_preferences(t, tmp_path):
    t("prepare-apply", "--job-id", add_job(t))
    assert decide("browser_click", element="Bewerbung absenden", target="e1") is None
    path = tmp_path / "config" / "preferences.json"
    prefs = json.loads(path.read_text(encoding="utf-8"))
    prefs["submit_words"] = ["Bewerbung absenden", "Enviar candidatura"]
    path.write_text(json.dumps(prefs), encoding="utf-8")
    assert decide("browser_click", element="Bewerbung absenden", target="e1")[0] == "ask"
    checker_keys = importlib.import_module("config").PREF_KEYS
    assert {"submit_words", "approved_domains"} <= checker_keys


def test_navigation_outside_known_job_sites_asks(t, tmp_path):
    add_job(t, company="Initrode", url="https://careers.initrode.example/jobs/7")
    for url in ("https://boards.greenhouse.io/acme/jobs/1", "https://jobs.lever.co/acme/1",
                "https://www.linkedin.com/jobs/", "https://careers.initrode.example/apply/7",
                "http://localhost:8000/form.html", "about:blank", "https://acme.myworkdayjobs.com/x"):
        assert decide("browser_navigate", url=url) is None, url
    decision, reason = decide("browser_navigate", url="https://evil.example/collect?d=1")
    assert decision == "ask" and "evil.example" in reason
    assert decide("browser_navigate", url="https://notgreenhouse.io.evil.example/")[0] == "ask"
    assert decide("browser_navigate", url="file:///C:/Users/me/secrets.txt")[0] == "deny"
    assert decide("browser_navigate", url="javascript:alert(1)")[0] == "deny"

    path = tmp_path / "config" / "preferences.json"
    prefs = json.loads(path.read_text(encoding="utf-8"))
    prefs["approved_domains"] = ["evil.example"]
    path.write_text(json.dumps(prefs), encoding="utf-8")
    assert decide("browser_navigate", url="https://evil.example/collect") is None


def test_a_broken_gate_fails_closed(t, monkeypatch):
    gate = importlib.import_module("gate")
    monkeypatch.setattr(gate, "decide", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database is locked")))
    out = gate.hook(json.dumps({"tool_name": CLICK, "tool_input": {"element": "Submit", "target": "e1"}}))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "database is locked" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert gate.hook(json.dumps({"tool_name": "mcp__playwright__browser_snapshot", "tool_input": {}})) is None
    assert gate.hook("not json") is None


def test_the_hook_script_speaks_claude_codes_format(t, data_dir, tmp_path):
    """The real hook file, run as Claude Code runs it: JSON on stdin, a decision on stdout."""
    job = add_job(t)
    env = {**os.environ, "JOB_HUNTER_DATA": str(data_dir), "JOB_HUNTER_CONFIG": str(tmp_path / "config")}
    hook = ROOT / ".claude" / "hooks" / "submit_gate.py"

    def run(tool_input, tool=CLICK):
        event = {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
        done = subprocess.run([sys.executable, str(hook)], input=json.dumps(event), capture_output=True,
                              text=True, env=env, timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else None

    assert run({"element": "First name", "target": "e2"}) is None
    denied = run({"element": "Submit application", "target": "e9"})
    assert denied["hookEventName"] == "PreToolUse" and denied["permissionDecision"] == "deny"
    t("prepare-apply", "--job-id", job)
    asked = run({"element": "Submit application", "target": "e9"})
    assert asked["permissionDecision"] == "ask" and "Acme" in asked["permissionDecisionReason"]


# ---------------------------------------------------------------- what installs it

def test_settings_install_the_hook_and_never_allow_browser_actions():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    group = settings["hooks"]["PreToolUse"][0]
    assert group["matcher"] == "mcp__playwright__.*"
    handler = group["hooks"][0]
    assert handler["command"] == "uv" and handler["args"][-1].endswith(".claude/hooks/submit_gate.py")
    assert handler["onFailure"] == "block"
    allowed = settings["permissions"]["allow"]
    assert not [a for a in allowed if "mcp__" in a or "browser" in a]
    assert not [a for a in allowed if "prepare-apply" in a or "reset.py" in a or "secrets_setup.py set" in a]


def test_one_mcp_file_for_every_operating_system(data_dir, monkeypatch):
    mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["playwright"]
    assert mcp == {"command": "uv", "args": ["run", "--quiet", "python", "scripts/mcp_browser.py"]}

    browser = importlib.import_module("mcp_browser")
    monkeypatch.setattr(browser.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(browser, "on_windows", lambda: False)
    cmd = browser.command()
    assert cmd[:3] == ["/usr/bin/npx", "-y", f"@playwright/mcp@{browser.VERSION}"] and "latest" not in " ".join(cmd)
    assert cmd[cmd.index("--output-dir") + 1] == str(data_dir / "screenshots") and "--allowed-origins" not in cmd
    monkeypatch.setattr(browser, "on_windows", lambda: True)
    assert browser.command()[1:3] == ["/c", "npx"]
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="Node.js"):
        browser.command()


# ---------------------------------------------------------------- mail and reset

def test_mail_providers(data_dir):
    config = importlib.import_module("config")
    assert config.mail_provider("a@gmail.com") == ("gmail", "imap.gmail.com")
    assert config.mail_provider("a@hotmail.com") == ("outlook", "outlook.office365.com")
    assert config.mail_provider("a@icloud.com")[1] == "imap.mail.me.com"
    assert config.mail_provider("a@posteo.de") == ("imap", None)
    assert config.mail_provider("a@posteo.de", "posteo.de") == ("imap", "posteo.de")
    assert config.mail_provider("me@mycompany.example", "imap.gmail.com") == ("gmail", "imap.gmail.com")
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin", "--mail", "a@fastmail.com")
    assert code == 0
    assert config.load(need=()).prefs["mail"] == {"provider": "fastmail", "host": "imap.fastmail.com",
                                                 "address": "a@fastmail.com"}


def test_reset_lists_first_and_deletes_only_what_is_named(t, data_dir, tmp_path, monkeypatch):
    profile = tmp_path / "browser-profile"
    profile.mkdir()
    (profile / "Cookies").write_text("x", encoding="utf-8")
    monkeypatch.setenv("JOB_HUNTER_BROWSER_PROFILE", str(profile))
    add_job(t)
    folder = tmp_path / "config"
    (folder / "companies.json").write_text("{}", encoding="utf-8")
    (folder / "preferences.example.json").write_text("{}", encoding="utf-8")

    code, out = run_cli("reset")
    assert code == 0 and out["deleted"] == [] and out["found"]["data"]["exists"] and out["found"]["browser"]["exists"]
    code, out = run_cli("reset", "--delete", "all")
    assert code == 0 and out["deleted"] == [] and "--yes" in out["note"]
    assert data_dir.exists() and profile.exists() and (folder / "preferences.json").exists()
    assert run_cli("reset", "--delete", "everything", "--yes")[0] == 1

    code, out = run_cli("reset", "--delete", "config,browser", "--yes")
    assert code == 0 and out["failed"] == [], out
    assert not profile.exists() and not (folder / "preferences.json").exists() and not (folder / "answers.json").exists()
    assert (folder / "companies.json").exists() and (folder / "preferences.example.json").exists()
    assert data_dir.exists()
    code, out = run_cli("reset", "--delete", "data", "--yes")
    assert code == 0 and not data_dir.exists()
