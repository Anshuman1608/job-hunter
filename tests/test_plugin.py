"""The plugin package: its manifest, hook, browser server, generated skill, and the folder for the user's files."""
from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest

from helpers import run_cli

ROOT = Path(__file__).resolve().parent.parent


def read(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_the_manifest_and_the_marketplace_name_the_same_plugin():
    plugin, market = read(".claude-plugin/plugin.json"), read(".claude-plugin/marketplace.json")
    assert plugin["name"] == "job-hunter" and plugin["license"] == "MIT"
    assert market["owner"]["name"] and [p["name"] for p in market["plugins"]] == ["job-hunter"]
    assert market["plugins"][0]["source"] == "./"
    assert plugin["mcpServers"] == "./plugin.mcp.json" and (ROOT / "plugin.mcp.json").exists()


def test_the_plugin_starts_the_pinned_browser_from_its_own_folder():
    server = read("plugin.mcp.json")["mcpServers"]["playwright"]
    assert server["command"] == "uv"
    assert server["args"] == ["run", "--quiet", "--project", "${CLAUDE_PLUGIN_ROOT}", "python",
                              "${CLAUDE_PLUGIN_ROOT}/scripts/mcp_browser.py"]
    # the cloned project keeps its own file, with paths relative to the project
    assert read(".mcp.json")["mcpServers"]["playwright"]["args"][-1] == "scripts/mcp_browser.py"


def test_the_plugin_hook_gates_the_browser_tools_under_both_names():
    entry, = read("hooks/hooks.json")["hooks"]["PreToolUse"]
    matcher = re.compile(entry["matcher"])
    for tool in ("mcp__plugin_job-hunter_playwright__browser_click", "mcp__playwright__browser_click",
                 "mcp__plugin_job-hunter_playwright__browser_run_code_unsafe"):
        assert matcher.fullmatch(tool)
    assert not matcher.fullmatch("mcp__github__create_issue") and not matcher.fullmatch("Bash")
    hook, = entry["hooks"]
    assert hook["onFailure"] == "block" and hook["command"] == "uv"
    assert hook["args"][-1] == "${CLAUDE_PLUGIN_ROOT}/.claude/hooks/submit_gate.py"
    assert hook["args"][2:4] == ["--project", "${CLAUDE_PLUGIN_ROOT}"]      # it runs in the user's folder, not here
    assert (ROOT / ".claude" / "hooks" / "submit_gate.py").exists()


def test_the_gate_treats_the_plugins_tool_names_like_the_projects(data_dir, tmp_path):
    (tmp_path / "config").mkdir()
    gate = importlib.import_module("gate")
    click = {"element": "Submit application button", "ref": "e1"}
    for name in ("mcp__playwright__browser_click", "mcp__plugin_job-hunter_playwright__browser_click"):
        decision, why = gate.decide(name, click)
        assert decision == "deny" and "prepare-apply" in why
    assert gate.decide("mcp__plugin_job-hunter_playwright__browser_snapshot", {}) is None


def test_the_plugin_skill_is_built_from_the_project_skill_and_is_up_to_date():
    build = importlib.import_module("build_plugin")
    assert build.stale() == [], "run: uv run python scripts/build_plugin.py"
    skill = (ROOT / "skills" / "job-hunt" / "SKILL.md").read_text(encoding="utf-8")
    assert "uv run python scripts/" not in skill
    assert 'uv run --project "${CLAUDE_PLUGIN_ROOT}" python "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" <command>' in skill
    assert "~/job-hunter" in skill and "JOB_HUNTER_HOME" in skill
    notes = {p.name for p in (ROOT / "skills" / "job-hunt" / "reference").glob("*.md")}
    assert notes == {p.name for p in (ROOT / ".claude" / "skills" / "job-hunt" / "reference").glob("*.md")}
    for note in (ROOT / "skills" / "job-hunt" / "reference").glob("*.md"):
        assert "uv run python scripts/" not in note.read_text(encoding="utf-8")


def test_the_plugin_skill_pre_approves_scripts_only_never_the_browser():
    skill = (ROOT / "skills" / "job-hunt" / "SKILL.md").read_text(encoding="utf-8")
    front = skill.split("\n---\n", 1)[0]
    rules = [line.strip()[3:-1] for line in front.splitlines() if line.startswith("  - '")]
    assert len(rules) > 20 and all(r.startswith(("Bash(uv run ", "PowerShell(uv run ")) for r in rules)
    assert "mcp__" not in front and "browser" not in front.split("allowed-tools:")[1]
    assert not any("secrets_setup.py\" set" in r or "reset.py" in r or "schtasks" in r for r in rules)


def test_build_check_reports_a_stale_copy(tmp_path, monkeypatch):
    build = importlib.import_module("build_plugin")
    monkeypatch.setattr(build, "TARGET", tmp_path / "skills" / "job-hunt")
    assert "skills" in build.stale()[0]
    assert run_cli("build_plugin", "--check")[0] == 1
    assert run_cli("build_plugin")[0] == 0 and build.stale() == []
    (tmp_path / "skills" / "job-hunt" / "old.md").write_text("left over", encoding="utf-8")
    assert build.stale() == [str(Path("skills") / "job-hunt" / "old.md")]


# ---------------------------------------------------------------- where the user's files live

def test_a_plugin_install_is_recognised_by_its_folder():
    db = importlib.import_module("db")
    assert db.installed_as_plugin(Path.home() / ".claude" / "plugins" / "cache" / "job-hunter" / "job-hunter" / "abc123")
    assert not db.installed_as_plugin(Path.home() / "code" / "job-hunter")
    assert not db.installed_as_plugin(Path.home() / "plugins" / "job-hunter")
    assert not db.installed_as_plugin(ROOT)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The user's files in a folder of their own, away from the code."""
    from conftest import forget_scripts
    folder = tmp_path / "my job hunt"
    monkeypatch.setenv("JOB_HUNTER_HOME", str(folder))
    for name in ("JOB_HUNTER_DATA", "JOB_HUNTER_CONFIG", "JOB_HUNTER_BROWSER_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    forget_scripts()
    yield folder
    forget_scripts()


def test_one_folder_holds_the_data_the_config_and_the_browser_profile(home):
    db, config = importlib.import_module("db"), importlib.import_module("config")
    browser = importlib.import_module("mcp_browser")
    assert db.HOME == home and db.DATA == home / "data" and db.DB_PATH == home / "data" / "tracker.db"
    assert config.config_dir() == home / "config" and browser.profile_dir() == home / "browser-profile"
    assert db.ROOT == ROOT                                                    # the code stays where it is

    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin")
    assert code == 0, out
    assert (home / "config" / "preferences.json").exists() and (home / "config" / "answers.json").exists()
    assert run_cli("tracker", "init")[0] == 0 and (home / "data" / "tracker.db").exists()
    checks = {c["check"]: c for c in run_cli("config", "doctor")[1]["checks"]}
    assert str(home) in checks["your files"]["detail"] and "JOB_HUNTER_HOME" in checks["your files"]["detail"]


def test_the_starter_company_list_comes_from_the_code_until_the_user_has_their_own(home):
    config, search = importlib.import_module("config"), importlib.import_module("search")
    assert config.shipped_companies() == ROOT / "config" / "companies.json"
    assert "greenhouse" in search.load_companies()
    (home / "config").mkdir(parents=True)
    (home / "config" / "companies.local.json").write_text(json.dumps({"lever": {"mine": "Mine"}}), encoding="utf-8")
    assert search.load_companies()["lever"]["mine"] == "Mine"
    (home / "config" / "companies.json").write_text(json.dumps({"lever": {"only": "Only"}}), encoding="utf-8")
    assert config.shipped_companies() == home / "config" / "companies.json"
    assert set(search.load_companies()["lever"]) == {"only", "mine"}


def test_saved_mail_paths_are_shown_relative_to_the_users_folder(home):
    mail = importlib.import_module("mail_sync")
    assert mail.shown(home / "data" / "emails" / "pending.json") == str(Path("data") / "emails" / "pending.json")
    assert mail.shown(Path("/elsewhere/x.eml")) == str(Path("/elsewhere/x.eml"))


def test_without_the_setting_a_cloned_project_keeps_its_files_beside_the_code(monkeypatch):
    from conftest import forget_scripts
    for name in ("JOB_HUNTER_HOME", "JOB_HUNTER_DATA", "JOB_HUNTER_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    forget_scripts()
    db = importlib.import_module("db")
    assert db.HOME == ROOT and db.DATA == ROOT / "data"
    forget_scripts()
