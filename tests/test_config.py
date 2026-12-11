"""The config loader: v1 files still work, v2 files are validated, migration keeps results the same."""
from __future__ import annotations

import json
import shutil

import pytest

import helpers
from helpers import run_cli


@pytest.fixture
def folder(data_dir, tmp_path):
    """The test's own config folder, starting as a copy of the v1 test persona."""
    target = tmp_path / "config"
    shutil.copytree(helpers.CONFIG, target)
    return target


@pytest.fixture
def config(data_dir):
    import config
    return config


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- loading

def test_v1_files_load_through_the_compatibility_mapping(folder, config):
    cfg = config.load()
    assert cfg.version == 1 and "config.py migrate" in cfg.warnings[0]
    assert cfg.prefs["home"]["country"] == "India"
    assert set(cfg.prefs["home"]["work_regions"]) == {
        "india", "worldwide", "world wide", "anywhere", "global", "apac", "asia", "asia pacific",
        "international", "all countries"}
    assert cfg.prefs["mail"] == {"provider": "gmail", "host": "imap.gmail.com", "address": "me@example.com"}
    assert cfg.prefs["company_blocklist"] == ["*Okta*"]            # v1 matched anywhere in the name
    assert cfg.search["keywords"]["python"] == 5 and "keywords" not in cfg.profile
    assert cfg.search["titles"]["labels"]["strong"] == "AI-specific title"
    assert cfg.search["review_min_weight"] is None                 # v1 had no review list
    assert not (folder / "searches").exists()                      # nothing was written


def test_defaults_are_filled_in(folder, config):
    prefs = read(folder / "preferences.json")
    for key in ("min_match_score", "followup_after_days", "max_posting_age_days"):
        del prefs[key]
    write(folder / "preferences.json", prefs)
    cfg = config.load()
    assert (cfg.prefs["min_match_score"], cfg.prefs["followup_after_days"], cfg.prefs["max_posting_age_days"]) == (70, 7, 21)
    assert cfg.search["min_pre_score"] == 45 and cfg.search["max_experience_gap_years"] == 3


def test_missing_and_broken_files(data_dir, tmp_path, config):
    with pytest.raises(config.ConfigError, match="Missing config/preferences.json"):
        config.load()
    assert config.load_optional().prefs["ghosted_after_days"] == 30    # reports still work before setup

    folder = tmp_path / "config"
    write(folder / "preferences.json", {"config_version": 2})
    with pytest.raises(config.ConfigError, match="Missing config/profile.json"):
        config.load()
    write(folder / "profile.json", {"config_version": 2})
    with pytest.raises(config.ConfigError, match=r"Missing config/searches/default.json"):
        config.load()
    with pytest.raises(config.ConfigError, match=r"Missing config/searches/backend.json"):
        config.load("backend")

    (folder / "profile.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="not valid JSON"):
        config.load()


def test_newer_config_is_refused(folder, config):
    prefs = read(folder / "preferences.json")
    write(folder / "preferences.json", {**prefs, "config_version": 99})
    with pytest.raises(config.ConfigError, match="Update the code"):
        config.load()


def test_regions(config):
    germany = config.home_for("germany")
    assert germany["country"] == "Germany" and germany["country_names"] == ["germany", "deutschland"]
    assert {"germany", "eu", "emea", "dach", "worldwide"} <= set(germany["work_regions"])
    assert config.home_for("USA")["country"] == "United States"        # found by one of its names
    unknown = config.home_for("Atlantis")
    assert unknown["country_names"] == ["atlantis"] and "worldwide" in unknown["work_regions"]

    code, out = run_cli("config", "regions", "India")
    assert code == 0 and out["country"] == "India"


# ---------------------------------------------------------------- validation

def test_the_test_personas_are_valid(data_dir, monkeypatch, config):
    for name in ("java_germany", "pm_us"):
        monkeypatch.setenv("JOB_HUNTER_CONFIG", str(helpers.FIXTURES / "personas" / name))
        result = config.validate()
        assert result == {"ok": True, "version": 2, "evidence": "skipped: data/resume.txt not found; read the resume with scripts/resume.py", "errors": [], "warnings": []}, name


def test_validation_names_every_problem(data_dir, tmp_path, monkeypatch, config):
    folder = tmp_path / "config"
    shutil.copytree(helpers.FIXTURES / "personas" / "pm_us", folder)
    prefs, search, profile = (read(folder / "preferences.json"), read(folder / "searches" / "default.json"),
                              read(folder / "profile.json"))
    prefs["min_match_score"] = 170
    prefs["folowup_after_days"] = 5                                  # a typo
    prefs["locations"]["tiers"][1]["priority"] = 1                   # two tiers with the same priority
    prefs["locations"]["tiers"][0]["match"] = []
    prefs["home"]["work_regions"] = []
    prefs["home"]["country_only_tier"] = 9
    prefs["salary"]["currency"] = "dollars"
    search["titles"]["strong"] = []
    search["titles"]["related"] = []
    search["titles"]["base"] = []
    search["keywords"]["sql"] = "high"
    search["vocabulary"] = [["SQL"], []]
    profile["keywords"] = {"sql": 5}
    del profile["experience_years"]
    write(folder / "preferences.json", prefs)
    write(folder / "searches" / "default.json", search)
    write(folder / "profile.json", profile)

    code, out = run_cli("config", "validate")
    assert code == 1 and out["ok"] is False
    problems = {(e["file"], e["key"]) for e in out["errors"]}
    assert problems == {
        ("preferences.json", "min_match_score"), ("preferences.json", "locations.tiers"),
        ("preferences.json", "locations.tiers[0].match"), ("preferences.json", "home.work_regions"),
        ("preferences.json", "home.country_only_tier"), ("preferences.json", "salary.currency"),
        ("searches/default.json", "titles"), ("searches/default.json", "keywords.sql"),
        ("searches/default.json", "vocabulary"), ("profile.json", "keywords"), ("profile.json", "experience_years"),
    }
    assert ("preferences.json", "folowup_after_days") in {(w["file"], w["key"]) for w in out["warnings"]}


def test_a_term_both_wanted_and_excluded_is_a_warning(data_dir, tmp_path, config):
    folder = tmp_path / "config"
    shutil.copytree(helpers.FIXTURES / "personas" / "pm_us", folder)
    search = read(folder / "searches" / "default.json")
    search["titles"]["exclude"].append("Product Manager")
    write(folder / "searches" / "default.json", search)
    result = config.validate()
    assert result["ok"] is True
    assert any('"product manager"' in w["problem"] for w in result["warnings"])


def test_the_shipped_examples_are_valid(data_dir, tmp_path, config):
    folder = tmp_path / "config"
    (folder / "searches").mkdir(parents=True)
    examples = helpers.FIXTURES.parent.parent / "config"
    for name in ("preferences", "profile", "answers"):
        shutil.copy(examples / f"{name}.example.json", folder / f"{name}.json")
    shutil.copy(examples / "searches" / "default.example.json", folder / "searches" / "default.json")
    assert config.validate() == {"ok": True, "version": 2, "evidence": "skipped: data/resume.txt not found; read the resume with scripts/resume.py", "errors": [], "warnings": []}


def test_the_legacy_preset_is_a_valid_search_profile(config):
    checker = config._Checker()
    preset = read(config.PRESETS / "legacy-v1.json")
    config.check_search({**preset, "keywords": {"python": 5}}, checker)
    assert checker.errors == []


# ---------------------------------------------------------------- migration

def test_migrate_rewrites_v1_files_and_keeps_a_copy(folder, config):
    before = {f.name: f.read_text(encoding="utf-8") for f in folder.glob("*.json")}
    code, out = run_cli("config", "migrate")
    assert code == 0 and out["migrated"] is True and out["check"]["ok"] is True, out
    assert out["written"] == ["searches/default.json", "preferences.json", "profile.json"]

    from pathlib import Path
    for name in ("preferences.json", "profile.json"):
        assert (Path(out["backup"]) / name).read_text(encoding="utf-8") == before[name]
    assert not (Path(out["backup"]) / "companies.json").exists()

    prefs, profile, search = (read(folder / "preferences.json"), read(folder / "profile.json"),
                              read(folder / "searches" / "default.json"))
    assert prefs["config_version"] == 2 and "gmail" not in prefs and prefs["mail"]["address"] == "me@example.com"
    assert prefs["home"]["country"] == "India" and prefs["company_blocklist"] == ["*Okta*"]
    assert "keywords" not in profile and profile["experience_years"] == 6
    assert search["keywords"]["python"] == 5 and search["generated_from"]["preset"] == "legacy-v1"

    cfg = config.load()
    assert cfg.version == 2 and cfg.warnings == []
    assert run_cli("config", "migrate")[1] == {"migrated": False, "reason": "already at config version 2"}


def test_migration_does_not_change_search_results(folder, config):
    """The plan's check: the same search before and after migrating lists the same jobs."""
    today, postings = helpers.load_postings()
    golden = json.loads(helpers.GOLDEN.read_text(encoding="utf-8"))
    run_cli("config", "migrate")
    code, summary, added = helpers.run_search(postings, today, "--dry-run", config=folder)
    assert code == 0 and summary["config_warnings"] == []
    assert summary["dropped"] == golden["summary"]["dropped"]
    assert helpers.golden_view(added, golden["added"]) == [dict(a, job_id=None) for a in golden["added"]]


def test_doctor_reports_each_check(folder, config, monkeypatch):
    import keyring
    import secrets_setup
    monkeypatch.setattr(secrets_setup, "get_password", lambda address: None)
    monkeypatch.setattr(keyring, "get_keyring", lambda: object())          # some credential store exists
    monkeypatch.setattr(config, "claude_code_check", lambda: ("ok", "version 9.9.9"))
    code, out = run_cli("config", "doctor")
    checks = {c["check"]: c for c in out["checks"]}
    assert set(checks) == {"python", "uv", "npx", "config", "database", "browser server", "submission gate",
                           "claude code", "mail", "your files"}
    assert checks["python"]["status"] == "ok" and checks["database"]["status"] == "ok"
    assert checks["config"]["status"] == "warn" and "v1 files" in checks["config"]["detail"]
    assert checks["mail"]["status"] == "warn" and "no password stored" in checks["mail"]["detail"]
    assert checks["browser server"]["status"] == "ok" and "pinned to" in checks["browser server"]["detail"]
    assert checks["submission gate"]["status"] == "ok"

    from keyring.backends import fail
    monkeypatch.setattr(keyring, "get_keyring", lambda: fail.Keyring())    # a headless Linux machine
    mail = {c["check"]: c for c in run_cli("config", "doctor")[1]["checks"]}["mail"]
    assert mail["status"] == "warn" and "credential store" in mail["detail"]


def test_claude_code_version_check(config, monkeypatch):
    import subprocess
    import types
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    assert config.claude_code_check()[0] == "warn"
    monkeypatch.setattr(config.shutil, "which", lambda name: "claude")
    for text, status in (("2.1.345 (Claude Code)", "ok"), ("3.0.0 (Claude Code)", "ok"),
                         ("2.0.14 (Claude Code)", "warn"), ("garbage", "warn")):
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=text))
        assert config.claude_code_check()[0] == status, text
