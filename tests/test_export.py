"""The workbook and dashboard are built from the database and are safe against hostile text."""
from __future__ import annotations

import shutil

import pytest
from openpyxl import load_workbook

import helpers
from helpers import run_cli


@pytest.fixture
def project(data_dir, tmp_path):
    """A data folder with the test persona's config beside it, as export.py expects."""
    import db
    db.ROOT = tmp_path
    shutil.copytree(helpers.CONFIG, tmp_path / "config")
    return db


def seed():
    def t(*argv):
        code, out = run_cli("tracker", *argv)
        assert code == 0, out
        return out
    t("add-job", "--company", "=HYPERLINK(\"http://evil.example\")", "--title", "AI Engineer </script><script>alert(1)",
      "--location", "Remote", "--url", "https://example.com/1", "--score", 88)
    t("add-job", "--company", "Globex", "--title", "ML Engineer", "--location", "Bengaluru",
      "--url", "https://example.com/2", "--score", 75)
    t("add-job", "--company", "Initech", "--title", "Engineer", "--url", "https://example.com/3")
    t("apply", "--job-id", 1, "--applied-at", "2026-11-20", "--method", "greenhouse")
    t("apply", "--job-id", 2, "--applied-at", "2026-12-02", "--method", "lever")
    t("set-status", "--app-id", 2, "--status", "interview", "--reason", "email")
    t("add-interview", "--app-id", 2, "--round", "Technical", "--scheduled-at", "2026-12-30 10:00")
    t("add-contact", "--email", "hr@globex.example", "--name", "+Sam", "--company", "Globex")
    t("add-email", "--message-id", "<1@x>", "--app-id", 2, "--contact-id", 1, "--sender", "Sam", "--subject", "@Hello",
      "--received-at", "2026-12-05", "--category", "interview", "--summary", "invite")
    t("decide-job", "--job-id", 3, "--decision", "skipped", "--reason", "-not relevant")


def test_export_builds_both_files(project):
    seed()
    code, out = run_cli("export")
    assert code == 0 and out["applications"] == 2

    wb = load_workbook(out["workbook"])
    assert wb.sheetnames == ["Dashboard", "Action Needed", "All Applications", "2026-12", "2026-11",
                             "HR Contacts", "Email Log", "Interviews", "Not Applied"]
    html = open(out["dashboard"], encoding="utf-8").read()
    assert "/*__DATA__*/null" not in html and "Globex" in html


def test_workbook_text_cannot_become_a_formula(project):
    seed()
    _, out = run_cli("export")
    wb = load_workbook(out["workbook"])
    texts = [c for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for c in row if isinstance(c, str)]
    assert any(c.startswith("'=HYPERLINK") for c in texts)
    risky = [c for c in texts if c[:1] in ("=", "+", "@") or (c[:1] == "-" and c != "-")]
    assert risky == [], risky


def test_dashboard_data_cannot_close_the_script_block(project):
    seed()
    _, out = run_cli("export")
    html = open(out["dashboard"], encoding="utf-8").read()
    assert "</script><script>alert(1)" not in html
    assert "<\\/script><script>alert(1)" in html


def test_export_works_with_an_empty_tracker(project):
    code, out = run_cli("export")
    assert code == 0 and out["applications"] == 0


def test_insights_report(project):
    seed()
    import insights
    insights.CONFIG = project.ROOT / "config"
    code, out = run_cli("insights")
    assert code == 0
    funnel, gaps = out["funnel"], out["gaps"]
    assert funnel["overall"]["total_applied"] == 2
    assert {g["group"] for g in funnel["by_source"]} == {"unknown"}
    assert {g["group"] for g in funnel["by_role_kind"]} == {"AI-specific title"}
    assert gaps["jobs_analysed"] == 0 and gaps["asked_for_but_not_on_resume"] == []
