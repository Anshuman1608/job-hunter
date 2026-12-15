"""Configuration: one loader for every script, plus validation, migration and an installation check.

    uv run python scripts/config.py validate     # check the config files; lists every problem
    uv run python scripts/config.py migrate      # upgrade v1 config files in place (a copy is kept)
    uv run python scripts/config.py doctor       # check the whole installation
    uv run python scripts/config.py regions "Germany"   # the region words for a country

validate also runs the evidence check: every skill, employer, job title, degree and certification
in profile.json must appear in data/resume.txt, or be listed under confirmed_by_user.

Files, all under config/ and never committed:
    preferences.json        what the user wants: locations, salary, limits, mail
    profile.json            facts from the resume; the only source for anything written on a form
    searches/<name>.json    a search profile: what to look for (titles, keywords, vocabulary)
    answers.json            answers for application forms

Files without "config_version" are v1. They still load: old keys are mapped in memory and the
search profile comes from presets/legacy-v1.json, so a v1 setup keeps giving the same results.
Nothing is rewritten until `migrate` is run.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import db

CONFIG_VERSION = 2
PROJECT = Path(__file__).resolve().parent.parent
PRESETS = PROJECT / "presets"
REGIONS_FILE = Path(__file__).with_name("regions.json")

PREF_DEFAULTS = {
    "apply_mode": "approve_first",
    "min_match_score": 70,
    "max_applications_per_run": 10,
    "max_posting_age_days": 21,
    "followup_after_days": 7,
    "ghosted_after_days": 30,
    "company_blocklist": [],
    "company_wishlist": [],
    "sites": {},
    "followup_emails": "draft_only",
    "discreet": False,
}
# How a job site in preferences["sites"] is used (see gate.py):
#   assisted  found and filled by Claude; the user clicks the final button
#   approve   Claude clicks the final button after Claude Code asks the user and they say yes
#   off       not searched and never applied on
SITE_MODES = ("assisted", "approve", "off")
SEARCH_DEFAULTS = {
    "titles": {"strong": [], "related": [], "base": [], "exclude": [], "labels": {}},
    "seniority": {"target": [], "stretch": [], "below": []},
    "keywords": {},
    "keyword_full_marks": 30,
    "review_min_weight": None,
    "vocabulary": [],
    "source_tags": {},
    "min_pre_score": 45,
    "max_experience_gap_years": 3,
    "site_queries": [],
}
# Mail providers: IMAP server, and where the user creates a password for an app to read mail.
MAIL_PROVIDERS = {
    "gmail": {"host": "imap.gmail.com", "domains": ["gmail.com", "googlemail.com"],
              "password": "an app password from https://myaccount.google.com/apppasswords (2-step verification on)"},
    "outlook": {"host": "outlook.office365.com", "domains": ["outlook.com", "hotmail.com", "live.com", "msn.com"],
                "password": "an app password from account.microsoft.com > Security; Microsoft may refuse "
                            "password logins for IMAP on some accounts"},
    "yahoo": {"host": "imap.mail.yahoo.com", "domains": ["yahoo.com", "ymail.com", "yahoo.co.uk", "yahoo.co.in"],
              "password": "an app password from Yahoo Account Security"},
    "icloud": {"host": "imap.mail.me.com", "domains": ["icloud.com", "me.com", "mac.com"],
               "password": "an app-specific password from appleid.apple.com"},
    "fastmail": {"host": "imap.fastmail.com", "domains": ["fastmail.com", "fastmail.fm"],
                 "password": "an app password from Fastmail Settings > Privacy & Security"},
    "zoho": {"host": "imap.zoho.com", "domains": ["zoho.com", "zohomail.com"],
             "password": "an app-specific password from Zoho Accounts > Security (IMAP must be enabled)"},
    "gmx": {"host": "imap.gmx.net", "domains": ["gmx.net", "gmx.de", "gmx.com"],
            "password": "your mailbox password, after enabling IMAP in GMX settings"},
}


def mail_provider(address: str, host: str | None = None) -> tuple[str, str | None]:
    """(provider name, IMAP host) for an address; ("imap", host) when the provider is not listed."""
    domain = address.rsplit("@", 1)[-1].lower()
    for name, p in MAIL_PROVIDERS.items():
        if domain in p["domains"] or (host and host.lower() == p["host"]):
            return name, host or p["host"]
    return "imap", host


TITLE_LABELS = {"strong": "Target title", "related": "Adjacent title", "base": "General title"}


class ConfigError(Exception):
    pass


@dataclass
class Config:
    prefs: dict
    profile: dict
    search: dict
    answers: dict
    version: int                      # 1 when the files on disk are v1 and were mapped in memory
    campaign: str = "default"
    warnings: list[str] = field(default_factory=list)


def config_dir() -> Path:
    return Path(os.environ.get("JOB_HUNTER_CONFIG") or db.HOME / "config")


def shipped_companies() -> Path:
    """The starter company list. Read from the user's config folder, or from the code when the
    user's files live elsewhere (JOB_HUNTER_HOME) and they have not put their own copy there."""
    own = config_dir() / "companies.json"
    if own.exists() or db.HOME == db.ROOT:
        return own
    return PROJECT / "config" / "companies.json"


def _read(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ConfigError(f"config/{path.name} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"config/{path.name} must hold a JSON object.")
    return data


def _missing(name: str) -> ConfigError:
    example = name.replace(".json", ".example.json")
    return ConfigError(f"Missing config/{name}. Copy config/{example} and fill it in.")


# ---------------------------------------------------------------- regions

def regions() -> dict:
    return json.loads(REGIONS_FILE.read_text(encoding="utf-8"))


def home_for(country: str) -> dict:
    """The home block for a country: its names, and the region words a remote posting may use."""
    data = regions()
    key = next((k for k in data["countries"] if k.lower() == country.strip().lower()), None)
    if key is None:
        key = next((k for k, v in data["countries"].items() if country.strip().lower() in v["aliases"]), None)
    if key is None:
        return {"country": country.strip(), "country_names": [country.strip().lower()],
                "work_regions": [country.strip().lower(), *data["global"]], "country_only_tier": None}
    entry = data["countries"][key]
    return {"country": key, "country_names": list(entry["aliases"]),
            "work_regions": [*entry["aliases"], *data["global"], *entry["regions"]], "country_only_tier": None}


# ---------------------------------------------------------------- v1 files, mapped in memory

def upgrade_prefs(prefs: dict) -> dict:
    """A v1 preferences dict in v2 shape. v1 was written for a candidate in India."""
    out = {k: v for k, v in prefs.items()
           if k not in ("gmail", "current_ctc", "expected_ctc", "title_filters", "min_pre_score",
                        "max_experience_gap_years", "target_roles", "excluded_roles")}
    out["config_version"] = CONFIG_VERSION
    out["home"] = home_for("India")
    out["salary"] = {"currency": None, "period": "year",
                     "current": prefs.get("current_ctc"), "expected": prefs.get("expected_ctc")}
    gmail = prefs.get("gmail") or {}
    if gmail.get("address"):
        out["mail"] = {"provider": "gmail", "host": "imap.gmail.com", "address": gmail["address"]}
    # v1 matched blocklist entries anywhere in a company name; "*x*" keeps exactly that.
    out["company_blocklist"] = [b if "*" in b else f"*{b}*" for b in prefs.get("company_blocklist", [])]
    return out


def legacy_search(prefs: dict, profile: dict) -> dict:
    """The search profile a v1 setup behaves as: v1's built-in lists plus the user's own settings."""
    search = json.loads((PRESETS / "legacy-v1.json").read_text(encoding="utf-8"))
    extra = prefs.get("title_filters") or {}
    titles = search["titles"]
    titles["strong"] += extra.get("strong", [])
    titles["related"] += extra.get("mid", [])
    titles["base"] += extra.get("base", [])
    allowed = {t.lower() for t in extra.get("allow", [])}
    titles["exclude"] = [t for t in titles["exclude"] + extra.get("exclude", []) if t not in allowed]
    search["keywords"] = dict(profile.get("keywords", {}))
    search["keyword_full_marks"] = profile.get("keyword_full_marks", 30)
    for key in ("min_pre_score", "max_experience_gap_years"):
        if key in prefs:
            search[key] = prefs[key]
    return search


def upgrade_profile(profile: dict) -> dict:
    out = {k: v for k, v in profile.items() if k not in ("keywords", "keyword_full_marks", "_keywords_note")}
    out["config_version"] = CONFIG_VERSION
    return out


# ---------------------------------------------------------------- loading

def _with_defaults(data: dict, defaults: dict) -> dict:
    out = copy.deepcopy(defaults)
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def _check_version(name: str, data: dict) -> None:
    version = data.get("config_version", 1)
    if isinstance(version, int) and version > CONFIG_VERSION:
        raise ConfigError(f"config/{name} is version {version}; this code reads up to {CONFIG_VERSION}. "
                          "Update the code.")


def load(campaign: str = "default", need: tuple[str, ...] = ("preferences", "profile", "search")) -> Config:
    """Read the config with defaults filled in. `need` names the files that must exist."""
    folder = config_dir()
    prefs = _read(folder / "preferences.json")
    profile = _read(folder / "profile.json")
    search = _read(folder / "searches" / f"{campaign}.json")
    answers = _read(folder / "answers.json") or {}
    if prefs is None and "preferences" in need:
        raise _missing("preferences.json")
    if profile is None and "profile" in need:
        raise _missing("profile.json")
    prefs, profile = prefs or {}, profile or {}
    for name, data in (("preferences.json", prefs), ("profile.json", profile),
                       (f"searches/{campaign}.json", search or {}), ("answers.json", answers)):
        _check_version(name, data)

    warnings: list[str] = []
    version = CONFIG_VERSION
    if prefs and "config_version" not in prefs:
        version = 1
        warnings.append("These are v1 config files, read through a compatibility mapping. "
                        "Run: uv run python scripts/config.py migrate")
        if search is None and campaign == "default":
            search = legacy_search(prefs, profile)
        prefs = upgrade_prefs(prefs)
        profile = upgrade_profile(profile)
    if search is None:
        if "search" in need:
            raise _missing(f"searches/{campaign}.json")
        search = {}

    prefs = _with_defaults(prefs, PREF_DEFAULTS)
    search = _with_defaults(search, SEARCH_DEFAULTS)
    search["titles"]["labels"] = {**TITLE_LABELS, **search["titles"]["labels"]}
    made = search.get("generated_from") if isinstance(search.get("generated_from"), dict) else {}
    if made.get("confirmed") is False:
        warnings.append("This search profile was generated and not confirmed yet. Run scripts/preview.py, "
                        "show the user what it keeps and drops, then preview.py --confirm.")
    if resume_state(prefs, search)["changed"]:
        warnings.append("The resume has changed since the search profile was made. Run /job-hunt profile.")
    return Config(prefs=prefs, profile=profile, search=search, answers=answers, version=version,
                  campaign=campaign, warnings=warnings)


def load_optional(campaign: str = "default") -> Config:
    """For reports that should still work before setup: missing files become empty."""
    return load(campaign, need=())


# ---------------------------------------------------------------- the resume behind the config

def resume_meta() -> dict:
    """What resume.py recorded when it last read the resume: source, copy, sha256."""
    try:
        return json.loads((db.DATA / "resume.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def file_sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def resume_state(prefs: dict, search: dict) -> dict:
    """Whether the resume file differs from the one the search profile was generated from."""
    meta = resume_meta()
    made = search.get("generated_from") if isinstance(search.get("generated_from"), dict) else {}
    built_from = made.get("resume_sha256")
    out = {"resume": None, "read_at": meta.get("extracted_at"), "search_profile_built_from": built_from,
           "changed": False}
    current = None
    for candidate in (meta.get("source"), prefs.get("resume_path"), meta.get("copy")):
        try:
            if candidate and Path(candidate).is_file():
                out["resume"], current = str(candidate), file_sha256(candidate)
                break
        except OSError:
            continue
    if current is None:
        current = meta.get("sha256")
    if current:
        changed_since_read = bool(meta.get("sha256")) and meta["sha256"] != current
        out["changed"] = changed_since_read or (bool(built_from) and built_from != current)
    return out


def _plain(text) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\u00a0", " ").lower()).strip()


def _squashed(text) -> str:
    return re.sub(r"[^a-z0-9+#]", "", str(text or "").lower())


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _numbers(text) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUMBER.findall(str(text or ""))}


class Evidence:
    """Answers "does the resume say this?" for the profile's facts."""

    def __init__(self, resume_text: str, confirmed=()):
        self.text = _plain(resume_text)
        self.squashed = _squashed(resume_text)
        self.numbers = _numbers(resume_text)
        self.confirmed = {_plain(c.get("item")) for c in confirmed if isinstance(c, dict)}

    def has(self, item) -> bool:
        plain = _plain(item)
        if not plain or plain in self.confirmed:
            return True
        if len(_squashed(item)) <= 3:      # "Go", "R", "C": whole words only, and not the start of "C++"
            return re.search(rf"(?<![a-z0-9]){re.escape(plain)}(?![a-z0-9+#])", self.text) is not None
        return plain in self.text or _squashed(item) in self.squashed

    def missing_numbers(self, sentence) -> list[str]:
        if _plain(sentence) in self.confirmed:
            return []
        return sorted(n for n in _numbers(sentence) if n not in self.numbers and _plain(n) not in self.confirmed)


def profile_facts(profile: dict) -> list[tuple[str, str]]:
    """(key, value) for each fact in the profile that must be backed by the resume."""
    facts: list[tuple[str, str]] = []

    def add(key, value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("title")
        if isinstance(value, str) and value.strip():
            facts.append((key, value.strip()))

    skills = profile.get("skills")
    if isinstance(skills, dict):
        for group, items in skills.items():
            for i, item in enumerate(items if isinstance(items, list) else [items]):
                add(f"skills.{group}[{i}]", item)
    elif isinstance(skills, list):
        for i, item in enumerate(skills):
            add(f"skills[{i}]", item)
    add("current_company", profile.get("current_company"))
    add("current_title", profile.get("current_title"))
    for i, job in enumerate(profile.get("experience") or []):
        if isinstance(job, dict):
            add(f"experience[{i}].company", job.get("company"))
            add(f"experience[{i}].title", job.get("title"))
    for i, school in enumerate(profile.get("education") or []):
        if isinstance(school, dict):
            add(f"education[{i}].degree", school.get("degree"))
            add(f"education[{i}].institution", school.get("institution"))
    for i, cert in enumerate(profile.get("certifications") or []):
        add(f"certifications[{i}]", cert)
    return facts


def check_evidence(profile: dict, c: "_Checker", file="profile.json") -> str:
    """Every fact in the profile must be in the resume text or confirmed by the user."""
    resume = db.DATA / "resume.txt"
    if not resume.exists():
        return "skipped: data/resume.txt not found; read the resume with scripts/resume.py"
    confirmed = profile.get("confirmed_by_user") or []
    if not c.expect(isinstance(confirmed, list) and all(
            isinstance(x, dict) and isinstance(x.get("item"), str) and x["item"].strip()
            and isinstance(x.get("date"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", x["date"])
            for x in confirmed), file, "confirmed_by_user",
            'must be a list of {"item": "...", "date": "YYYY-MM-DD"}: what the user confirmed, and when'):
        confirmed = []
    evidence = Evidence(resume.read_text(encoding="utf-8"), confirmed)
    fix = "Use the resume's own wording, remove it, or ask the user and list it under confirmed_by_user."
    for key, value in profile_facts(profile):
        if not evidence.has(value):
            c.error(file, key, f'"{value}" is not in the resume. {fix}')
    sentences = [(f"highlights[{i}]", h) for i, h in enumerate(profile.get("highlights") or [])]
    for i, job in enumerate(profile.get("experience") or []):
        if isinstance(job, dict):
            sentences += [(f"experience[{i}].points[{j}]", pt) for j, pt in enumerate(job.get("points") or [])]
    for key, sentence in sentences:
        if isinstance(sentence, str):
            missing = evidence.missing_numbers(sentence)
            if missing:
                c.error(file, key, f"the number{'s' if len(missing) > 1 else ''} {', '.join(missing)} "
                                   f"{'are' if len(missing) > 1 else 'is'} not in the resume. Quote figures "
                                   "exactly as the resume gives them, or ask the user and list the sentence "
                                   "under confirmed_by_user.")
    return "checked"


# ---------------------------------------------------------------- validation

class _Checker:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []

    def error(self, file, path, problem):
        self.errors.append({"file": file, "key": path, "problem": problem})

    def warn(self, file, path, problem):
        self.warnings.append({"file": file, "key": path, "problem": problem})

    def expect(self, ok, file, path, problem) -> bool:
        if not ok:
            self.error(file, path, problem)
        return bool(ok)

    def strings(self, value, file, path, allow_empty=True) -> bool:
        ok = isinstance(value, list) and all(isinstance(x, str) and x.strip() for x in value)
        ok = ok and (allow_empty or len(value) > 0)
        return self.expect(ok, file, path, "must be a list of text values" + ("" if allow_empty else ", not empty"))

    def number(self, value, file, path, lo=None, hi=None, whole=False, optional=False) -> bool:
        if value is None and optional:
            return True
        ok = isinstance(value, int if whole else (int, float)) and not isinstance(value, bool)
        ok = ok and (lo is None or value >= lo) and (hi is None or value <= hi)
        bounds = f" between {lo} and {hi}" if lo is not None and hi is not None else f" of at least {lo}" if lo is not None else ""
        return self.expect(ok, file, path, f"must be a {'whole ' if whole else ''}number{bounds}")

    def unknown(self, data, known, file):
        for key in data:
            if not key.startswith("_") and key not in known:
                self.warn(file, key, "not a recognised key; check the spelling")


PREF_KEYS = {"config_version", "resume_path", "apply_mode", "min_match_score", "max_applications_per_run",
             "max_posting_age_days", "followup_after_days", "ghosted_after_days", "locations", "home", "salary",
             "notice_period_days", "company_blocklist", "company_wishlist", "sites", "followup_emails", "mail",
             "discreet", "approved_domains", "submit_words"}
PROFILE_KEYS = {"config_version", "name", "email", "phone", "location", "links", "headline", "experience_years",
                "current_company", "current_title", "summary", "highlights", "skills", "experience", "education",
                "certifications", "languages", "target_roles", "confirmed_by_user"}
SEARCH_KEYS = {"config_version", "generated_from", "titles", "seniority", "keywords", "keyword_full_marks",
               "review_min_weight", "vocabulary", "source_tags", "min_pre_score", "max_experience_gap_years",
               "site_queries"}
ANSWER_KEYS = {"config_version", "answers", "ask_user", "never_answer_without_asking"}


def check_prefs(p: dict, c: _Checker, file="preferences.json") -> None:
    c.unknown(p, PREF_KEYS, file)
    c.expect(p.get("apply_mode") in ("approve_first",), file, "apply_mode", 'must be "approve_first"')
    c.number(p.get("min_match_score"), file, "min_match_score", 0, 100, whole=True)
    for key in ("max_applications_per_run", "max_posting_age_days", "followup_after_days", "ghosted_after_days"):
        c.number(p.get(key), file, key, 1, whole=True)
    if isinstance(p.get("followup_after_days"), int) and isinstance(p.get("ghosted_after_days"), int):
        c.expect(p["followup_after_days"] < p["ghosted_after_days"], file, "ghosted_after_days",
                 "must be larger than followup_after_days")
    c.number(p.get("notice_period_days"), file, "notice_period_days", 0, whole=True, optional=True)
    c.strings(p.get("company_blocklist"), file, "company_blocklist")
    c.strings(p.get("company_wishlist"), file, "company_wishlist")
    if c.expect(isinstance(p.get("sites"), dict), file, "sites", "must be an object of site name to mode"):
        for site, mode in p["sites"].items():
            c.expect(mode in SITE_MODES, file, f"sites.{site}",
                     "must be " + ", ".join(f'"{m}"' for m in SITE_MODES))
    c.expect(isinstance(p.get("discreet"), bool), file, "discreet", "must be true or false")
    for key in ("approved_domains", "submit_words"):
        if key in p:
            c.strings(p[key], file, key)

    tiers = (p.get("locations") or {}).get("tiers") if isinstance(p.get("locations"), dict) else None
    priorities: list = []
    if c.expect(isinstance(tiers, list) and tiers, file, "locations.tiers", "must list at least one location tier"):
        for i, t in enumerate(tiers):
            where = f"locations.tiers[{i}]"
            if not c.expect(isinstance(t, dict), file, where, "must be an object"):
                continue
            c.number(t.get("priority"), file, f"{where}.priority", 1, whole=True)
            c.expect(isinstance(t.get("label"), str) and t.get("label", "").strip(), file, f"{where}.label",
                     "must be a short name for the tier")
            c.number(t.get("location_score"), file, f"{where}.location_score", 0, 15)
            c.strings(t.get("match"), file, f"{where}.match", allow_empty=False)
            priorities.append(t.get("priority"))
        c.expect(len(set(priorities)) == len(priorities), file, "locations.tiers", "each tier needs its own priority")

    home = p.get("home")
    if c.expect(isinstance(home, dict), file, "home", "must say where the candidate is based: country and work_regions"):
        c.expect(isinstance(home.get("country"), str) and home.get("country", "").strip(), file, "home.country",
                 "must be the candidate's country")
        c.strings(home.get("country_names", []), file, "home.country_names")
        c.strings(home.get("work_regions"), file, "home.work_regions", allow_empty=False)
        tier = home.get("country_only_tier")
        c.expect(tier is None or tier in priorities, file, "home.country_only_tier",
                 "must be null or the priority of one of the location tiers")

    salary = p.get("salary")
    if salary is not None and c.expect(isinstance(salary, dict), file, "salary", "must be an object"):
        c.expect(salary.get("currency") is None or (isinstance(salary["currency"], str) and len(salary["currency"]) == 3),
                 file, "salary.currency", "must be a three-letter currency code such as USD, or null")
        c.expect(salary.get("period", "year") in ("year", "month", "week", "day", "hour"), file, "salary.period",
                 "must be year, month, week, day or hour")
        for key in ("current", "expected"):
            c.number(salary.get(key), file, f"salary.{key}", 0, optional=True)

    mail = p.get("mail")
    if mail is not None and c.expect(isinstance(mail, dict), file, "mail", "must be an object"):
        c.expect(isinstance(mail.get("address"), str) and "@" in mail.get("address", ""), file, "mail.address",
                 "must be an email address")
        c.expect(isinstance(mail.get("host"), str) and mail.get("host", "").strip(), file, "mail.host",
                 "must be the IMAP server, for example imap.gmail.com")


def check_profile(p: dict, c: _Checker, file="profile.json") -> None:
    c.unknown(p, PROFILE_KEYS, file)
    c.expect(isinstance(p.get("name"), str) and p.get("name", "").strip(), file, "name", "must be the candidate's name")
    c.number(p.get("experience_years"), file, "experience_years", 0, 60)
    for key in ("keywords", "keyword_full_marks"):
        if key in p:
            c.error(file, key, "search terms belong in the search profile, not beside the candidate's facts")
    for key in ("highlights", "certifications", "target_roles"):
        if key in p:
            c.strings(p[key], file, key)


def check_search(s: dict, c: _Checker, file="searches/default.json") -> None:
    c.unknown(s, SEARCH_KEYS, file)
    titles = s.get("titles")
    if c.expect(isinstance(titles, dict), file, "titles", "must hold the title lists"):
        wanted: set[str] = set()
        for key in ("strong", "related", "base", "exclude"):
            if c.strings(titles.get(key, []), file, f"titles.{key}") and key != "exclude":
                wanted |= {t.lower() for t in titles.get(key, [])}
        c.expect(wanted, file, "titles", "needs at least one term in strong, related or base, or nothing can match")
        for term in sorted(wanted & {t.lower() for t in titles.get("exclude", []) if isinstance(t, str)}):
            c.warn(file, "titles.exclude", f'"{term}" is also a wanted title term; the exclude list wins')
    seniority = s.get("seniority")
    if c.expect(isinstance(seniority, dict), file, "seniority", "must hold the seniority word lists"):
        for key in ("target", "stretch", "below"):
            c.strings(seniority.get(key, []), file, f"seniority.{key}")
    keywords = s.get("keywords")
    if c.expect(isinstance(keywords, dict), file, "keywords", "must map each search term to a weight"):
        for term, weight in keywords.items():
            c.number(weight, file, f"keywords.{term}", 0.5, 10)
        if not keywords:
            c.warn(file, "keywords", "no keywords: every job gets zero for skills")
    c.number(s.get("keyword_full_marks"), file, "keyword_full_marks", 1)
    c.number(s.get("review_min_weight"), file, "review_min_weight", 1, optional=True)
    c.number(s.get("min_pre_score"), file, "min_pre_score", 0, 100)
    c.number(s.get("max_experience_gap_years"), file, "max_experience_gap_years", 0)
    vocabulary = s.get("vocabulary")
    ok = isinstance(vocabulary, list) and all(
        isinstance(g, list) and g and all(isinstance(t, str) and t.strip() for t in g) for g in vocabulary)
    c.expect(ok, file, "vocabulary", "must be a list of groups, each a skill name followed by its other spellings")
    tags = s.get("source_tags")
    if c.expect(isinstance(tags, dict), file, "source_tags", "must map a source name to its tags"):
        for source, values in tags.items():
            c.strings(values, file, f"source_tags.{source}")
    c.strings(s.get("site_queries", []), file, "site_queries")


def check_answers(a: dict, c: _Checker, file="answers.json") -> None:
    c.unknown(a, ANSWER_KEYS, file)
    answers = a.get("answers", [])
    if c.expect(isinstance(answers, list), file, "answers", "must be a list"):
        for i, entry in enumerate(answers):
            ok = isinstance(entry, dict) and isinstance(entry.get("topic"), str) and isinstance(entry.get("matches"), list)
            c.expect(ok, file, f"answers[{i}]", "needs a topic and a list of matches")


def validate(campaign: str = "default") -> dict:
    """Check the files on disk. Returns {ok, version, errors, warnings}."""
    c = _Checker()
    try:
        cfg = load(campaign)
    except ConfigError as e:
        return {"ok": False, "errors": [{"file": "", "key": "", "problem": str(e)}], "warnings": []}
    check_prefs(cfg.prefs, c)
    if cfg.version == 1:
        # v1 kept search terms in the profile; that is what migrate moves out.
        check_profile({k: v for k, v in cfg.profile.items()}, c)
    else:
        check_profile(cfg.profile, c)
    check_search(cfg.search, c, f"searches/{campaign}.json")
    check_answers(cfg.answers, c)
    evidence = check_evidence(cfg.profile, c)
    for w in cfg.warnings:
        c.warn("", "", w)
    return {"ok": not c.errors, "version": cfg.version, "evidence": evidence,
            "errors": c.errors, "warnings": c.warnings}


def search_problems(cfg: Config) -> list[dict]:
    """Errors that stop a search: a broken preferences file or search profile. The profile is not needed."""
    c = _Checker()
    check_prefs(cfg.prefs, c)
    check_search(cfg.search, c, f"searches/{cfg.campaign}.json")
    return c.errors


# ---------------------------------------------------------------- migration

def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def migrate() -> dict:
    """Rewrite v1 config files as v2, after copying the originals to data/backups."""
    folder = config_dir()
    prefs, profile = _read(folder / "preferences.json"), _read(folder / "profile.json")
    if prefs is None:
        raise _missing("preferences.json")
    if "config_version" in prefs:
        return {"migrated": False, "reason": f"already at config version {prefs['config_version']}"}
    profile = profile or {}

    stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    backup = db.BACKUPS / f"config-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    for f in folder.glob("*.json"):
        if not f.name.endswith(".example.json") and f.name != "companies.json":
            shutil.copy2(f, backup / f.name)

    written = []
    search_file = folder / "searches" / "default.json"
    if not search_file.exists():
        search = legacy_search(prefs, profile)
        search["_note"] = "Migrated from v1: v1's built-in title lists plus your own settings. " \
                          "Set review_min_weight (for example 15) to see jobs whose title matches nothing " \
                          "but whose description fits."
        search["generated_from"] = {"preset": "legacy-v1", "date": dt.date.today().isoformat()}
        _write(search_file, search)
        written.append("searches/default.json")
    _write(folder / "preferences.json", upgrade_prefs(prefs))
    written.append("preferences.json")
    if profile:
        _write(folder / "profile.json", upgrade_profile(profile))
        written.append("profile.json")
    answers = _read(folder / "answers.json")
    if answers is not None and "config_version" not in answers:
        _write(folder / "answers.json", {"config_version": CONFIG_VERSION, **answers})
        written.append("answers.json")
    return {"migrated": True, "backup": str(backup), "written": written, "check": validate()}


# ---------------------------------------------------------------- doctor

TESTED_CLAUDE_CODE = (2, 1, 345)      # the submission gate was checked against this version


def claude_code_check() -> tuple[str, str]:
    """(status, detail): whether Claude Code is at least the version the gate was tested with."""
    import subprocess
    tested = ".".join(map(str, TESTED_CLAUDE_CODE))
    exe = shutil.which("claude")
    if not exe:
        return "warn", f"the claude command was not found on PATH, so its version was not checked (tested with {tested})"
    try:
        text = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30).stdout
        found = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
        version = tuple(int(x) for x in found.groups())
    except Exception as e:
        return "warn", f"could not read the Claude Code version ({type(e).__name__}); tested with {tested}"
    shown = ".".join(map(str, version))
    if version < TESTED_CLAUDE_CODE:
        return "warn", (f"version {shown} is older than {tested}, the version the submission gate was tested with. "
                        "Update Claude Code before applying to jobs.")
    return "ok", f"version {shown}"


def doctor() -> dict:
    checks = []

    def add(name, status, detail=""):
        checks.append({"check": name, "status": status, "detail": detail})

    plugin = db.installed_as_plugin()
    add("python", "ok" if sys.version_info >= (3, 12) else "fail", sys.version.split()[0])
    for tool, why in (("uv", "runs the scripts"), ("npx", "starts the browser server; install Node.js")):
        found = shutil.which(tool)
        add(tool, "ok" if found else "fail", found or f"not found: {why}")

    folder = config_dir()
    if not (folder / "preferences.json").exists():
        add("config", "fail", "no config/preferences.json yet; run /job-hunt setup")
    else:
        result = validate()
        detail = f"{len(result['errors'])} errors, {len(result['warnings'])} warnings"
        if str(result.get("evidence", "")).startswith("skipped"):
            detail += "; profile not checked against the resume (no data/resume.txt)"
        if result.get("version") == 1:
            detail += "; v1 files, run config.py migrate"
        add("config", "fail" if result["errors"] else "warn" if result["warnings"] else "ok", detail)

    try:
        con = db.connect()
        add("database", "ok", f"schema {db.schema_version(con)} at {db.DB_PATH}")
        con.close()
    except Exception as e:
        add("database", "fail", f"{type(e).__name__}: {e}")

    # the browser server and the submission gate
    try:
        import mcp_browser
        mcp_file = "plugin.mcp.json" if plugin else ".mcp.json"
        servers = (json.loads((PROJECT / mcp_file).read_text(encoding="utf-8")).get("mcpServers") or {})
        launcher = "mcp_browser.py" in json.dumps(servers.get("playwright") or {})
        add("browser server", "ok" if launcher else "warn",
            f"{mcp_browser.PACKAGE} pinned to {mcp_browser.VERSION}" if launcher else
            f"{mcp_file} does not start the browser through scripts/mcp_browser.py, so its version is not pinned")
    except (OSError, ValueError) as e:
        add("browser server", "fail", f"the browser server file could not be read: {e}")
    hook_file = PROJECT / "hooks" / "hooks.json" if plugin else PROJECT / ".claude" / "settings.json"
    try:
        settings = json.loads(hook_file.read_text(encoding="utf-8"))
        hooks = json.dumps((settings.get("hooks") or {}).get("PreToolUse") or [])
        installed = "submit_gate.py" in hooks and (PROJECT / ".claude" / "hooks" / "submit_gate.py").exists()
        add("submission gate", "ok" if installed else "fail",
            "the hook runs before every browser action" if installed else
            f"the PreToolUse hook for submit_gate.py is missing from {hook_file.name}; "
            "do not apply to jobs until it is restored")
    except (OSError, ValueError) as e:
        add("submission gate", "fail", f"{hook_file.name} could not be read: {e}")
    add("your files", "ok", f"{db.HOME} ({'installed as a plugin' if plugin else 'beside the code'}"
                            f"{'; set by JOB_HUNTER_HOME' if os.environ.get('JOB_HUNTER_HOME') else ''})")
    add("claude code", *claude_code_check())

    try:
        import keyring
        backend = type(keyring.get_keyring())
        usable = "fail" not in backend.__module__ and "null" not in backend.__module__
        address = (load_optional().prefs.get("mail") or {}).get("address")
        if not usable:
            add("mail", "warn", "no system credential store was found, so a mailbox password cannot be saved. "
                                "On Linux install and unlock gnome-keyring or KWallet (a Secret Service provider).")
        elif not address:
            add("mail", "warn", "no mail address in preferences; reply sync is off")
        else:
            import secrets_setup
            add("mail", "ok" if secrets_setup.get_password(address) else "warn",
                "password stored" if secrets_setup.get_password(address) else
                "no password stored; run scripts/secrets_setup.py set in your own terminal")
    except Exception as e:
        add("mail", "warn", f"could not check the credential store: {type(e).__name__}: {e}")

    worst = "fail" if any(c["status"] == "fail" for c in checks) else \
            "warn" if any(c["status"] == "warn" for c in checks) else "ok"
    return {"status": worst, "checks": checks}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Check, migrate and inspect the configuration")
    sub = ap.add_subparsers(dest="command", required=True)
    v = sub.add_parser("validate", help="check the config files")
    v.add_argument("--campaign", default="default")
    sub.add_parser("migrate", help="upgrade v1 config files in place")
    sub.add_parser("doctor", help="check the installation")
    r = sub.add_parser("regions", help="region words for a country")
    r.add_argument("country")
    args = ap.parse_args()
    try:
        if args.command == "validate":
            out = validate(args.campaign)
            code = 0 if out["ok"] else 1
        elif args.command == "migrate":
            out = migrate()
            code = 0
        elif args.command == "doctor":
            out = doctor()
            code = 0 if out["status"] != "fail" else 1
        else:
            out, code = home_for(args.country), 0
    except ConfigError as e:
        out, code = {"error": str(e)}, 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
