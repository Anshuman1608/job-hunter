"""First-time setup helpers: write the config files from answers, so nothing is edited by hand.

    uv run python scripts/onboard.py status                  # what setup has done, and the next step
    uv run python scripts/onboard.py preferences --country "Germany" --city "Berlin" --city "Munich=munich,münchen"
    uv run python scripts/onboard.py presets                 # the shipped starting points, best fit first
    uv run python scripts/onboard.py search --preset software-backend --want "platform engineer"

`preferences` writes config/preferences.json (and config/answers.json if there is none).
`search` writes config/searches/<campaign>.json from a preset, the profile and the resume text.
Both refuse to overwrite an existing file without --force, and keep a copy when they do.
The profile itself (config/profile.json) is written by Claude from data/resume.txt.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

import config
import db
from matching import TitleFilter, _any

SENIORITY_FILE = Path(__file__).with_name("seniority.json")
REMOTE_MATCH = ["remote", "work from home", "wfh"]
TIER_SCORES = [15, 12, 10, 8, 6, 5]
PROFILE_SKILL_WEIGHT = 3


class SetupError(Exception):
    pass


def _resume_text() -> str:
    path = db.DATA / "resume.txt"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _keep_copy(path: Path) -> str | None:
    """Copy a file that is about to be replaced into data/backups."""
    if not path.exists():
        return None
    folder = db.BACKUPS / f"config-{dt.datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, folder / path.name)
    return str(folder / path.name)


def _guard(path: Path, force: bool) -> str | None:
    if path.exists() and not force:
        raise SetupError(f"{path.name} already exists. Edit it, or repeat with --force to replace it "
                         "(a copy is kept in data/backups).")
    return _keep_copy(path)


# ---------------------------------------------------------------- preferences

def build_preferences(a) -> dict:
    tiers = []
    cities = []
    for entry in a.city or []:
        label, _, aliases = entry.partition("=")
        label = label.strip()
        if not label:
            raise SetupError(f'--city "{entry}" has no name.')
        match = [m.strip().lower() for m in aliases.split(",") if m.strip()] or [label.lower()]
        cities.append({"label": label, "match": list(dict.fromkeys(match))})
    remote = {"label": "Remote", "match": list(REMOTE_MATCH)}
    ordered = {"first": [remote, *cities], "last": [*cities, remote], "no": cities}[a.remote]
    if not ordered:
        raise SetupError("Nothing to search: give at least one --city, or allow remote roles.")
    for i, tier in enumerate(ordered):
        tiers.append({"priority": i + 1, "label": tier["label"],
                      "location_score": TIER_SCORES[min(i, len(TIER_SCORES) - 1)], "match": tier["match"]})

    meta = config.resume_meta()
    prefs = {
        "config_version": config.CONFIG_VERSION,
        "resume_path": meta.get("copy") or meta.get("source") or "",
        "apply_mode": "approve_first",
        "min_match_score": a.min_score,
        "max_applications_per_run": a.max_per_run,
        "max_posting_age_days": a.max_age_days,
        "followup_after_days": 7,
        "ghosted_after_days": 30,
        "home": config.home_for(a.country),
        "locations": {"tiers": tiers},
        "salary": {"currency": a.currency.upper() if a.currency else None, "period": a.salary_period,
                   "current": a.current_salary, "expected": a.expected_salary},
        "notice_period_days": a.notice_days,
        "company_blocklist": list(dict.fromkeys(a.block or [])),
        "company_wishlist": list(dict.fromkeys(a.wish or [])),
        "sites": parse_sites(a.site, a.country),
        "followup_emails": "draft_only",
        "discreet": a.discreet,
    }
    if a.mail:
        domain = a.mail.rsplit("@", 1)[-1].lower()
        provider, host = config.mail_provider(a.mail, a.mail_host)
        if not host:
            raise SetupError(f"Which IMAP server does {domain} use? Repeat with --mail-host <server>, "
                             "or leave --mail out to set up reply sync later.")
        prefs["mail"] = {"provider": provider, "host": host, "address": a.mail}
    return prefs


def write_preferences(a) -> dict:
    folder = config.config_dir()
    target = folder / "preferences.json"
    kept = _guard(target, a.force)
    prefs = build_preferences(a)
    checker = config._Checker()
    config.check_prefs(config._with_defaults(prefs, config.PREF_DEFAULTS), checker)
    if checker.errors:
        raise SetupError("Those answers do not make a valid preferences file: "
                         + "; ".join(f"{e['key']} {e['problem']}" for e in checker.errors))
    config._write(target, prefs)
    written = ["preferences.json"]
    answers = folder / "answers.json"
    example = config.PROJECT / "config" / "answers.example.json"
    if not answers.exists() and example.exists():
        data = json.loads(example.read_text(encoding="utf-8"))
        data["_note"] = "Answer bank for application forms. Claude fills forms only from this file and " \
                        "profile.json, and adds an answer here each time the user gives one."
        data["answers"] = []        # the example's answers are placeholders, not this user's
        config._write(answers, data)
        written.append("answers.json")
    known = prefs["home"]["country"] in config.regions()["countries"]
    return {"written": written, "replaced_copy": kept,
            "tiers": [f"{t['priority']}. {t['label']}" for t in prefs["locations"]["tiers"]],
            "home": prefs["home"]["country"], "work_regions": prefs["home"]["work_regions"],
            "notes": [] if known else [f"{prefs['home']['country']} has no built-in region list; remote roles "
                                       "are kept only when they name the country or say worldwide. Add region "
                                       "words to home.work_regions if the user can work across a wider area."]}


# ---------------------------------------------------------------- presets

def presets() -> dict[str, dict]:
    out = {}
    for f in sorted(config.PRESETS.glob("*.json")):
        if f.stem != "legacy-v1":
            out[f.stem] = json.loads(f.read_text(encoding="utf-8"))
    return out


def _clean(titles) -> list[str]:
    return [t for t in dict.fromkeys(t.strip() for t in titles if isinstance(t, str)) if t]


def _wanted_titles(profile: dict) -> list[str]:
    """The role the user holds now and the roles they said they want."""
    return _clean([*(profile.get("target_roles") or []), profile.get("current_title") or ""])


def _past_titles(profile: dict) -> list[str]:
    return _clean(j.get("title") or "" for j in (profile.get("experience") or [])[:4] if isinstance(j, dict))


def _profile_titles(profile: dict) -> list[str]:
    return _clean([*_wanted_titles(profile), *_past_titles(profile)])


def _said(group: list[str], text: str) -> bool:
    """Whether any spelling in a vocabulary group appears, as a whole word, in the text."""
    return _any(group).search(text) is not None


def preset_fit(preset: dict, profile: dict, resume: str) -> dict:
    text = f"{resume}\n{json.dumps(profile.get('skills') or [], ensure_ascii=False)}".lower()
    found = [g[0] for g in preset.get("vocabulary", []) if _said(g, text)]
    strong = _any(preset["titles"]["strong"])
    titles = [t for t in _profile_titles(profile) if strong and strong.search(t)]
    return {"fit": len(found) + 5 * len(titles), "titles_matched": titles, "skills_found": len(found),
            "skills_in_preset": len(preset.get("vocabulary", []))}


def list_presets() -> dict:
    cfg = config.load_optional()
    resume = _resume_text()
    rows = [{"preset": name, "about": p.get("_about", ""), **preset_fit(p, cfg.profile, resume)}
            for name, p in presets().items()]
    rows.sort(key=lambda r: -r["fit"])
    return {"presets": rows,
            "note": "fit counts the preset's skills found in the resume, plus 5 for each of the candidate's "
                    "titles it targets. Pick by reading, not by the number alone; 'none' builds from the profile only."
                    + ("" if resume else " No data/resume.txt yet, so fit is from the profile alone.")}


# ---------------------------------------------------------------- search profile

def seniority_band(years: float) -> dict:
    data = json.loads(SENIORITY_FILE.read_text(encoding="utf-8"))
    band = next(b for b in data["bands"] if b["under_years"] is None or years < b["under_years"])
    return {**band, "strip": data["strip"]}


def plain_title(title: str, strip: list[str]) -> str:
    """'Senior Backend Engineer II (Payments)' -> 'backend engineer'."""
    text = re.sub(r"\([^)]*\)", " ", title.lower())
    text = re.split(r"\s+[-–—|@,]\s+|,", text)[0]
    text = _any(strip).sub(" ", text)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#./& -]", " ", text)).strip(" -/&.")


def site_queries(want: list[str], profile: dict, limit: int = 4) -> list[str]:
    """What to type into a job site's search box: the roles asked for, else the role held now."""
    picked = [re.sub(r"\s+", " ", t).strip() for t in [*(want or []), *_wanted_titles(profile)]]
    if not any(picked):
        picked = [re.sub(r"\s+", " ", t).strip() for t in _past_titles(profile)[:1]]
    seen: dict[str, str] = {}
    for t in picked:
        if t and t.lower() not in seen:
            seen[t.lower()] = t
    return list(seen.values())[:limit]


def default_sites(country: str) -> dict:
    """LinkedIn everywhere, assisted. Naukri for India, where it is the main job board."""
    chosen = {"linkedin": "assisted"}
    if (country or "").strip().lower() in ("india", "bharat"):
        chosen["naukri"] = "approve"
    return chosen


def parse_sites(entries: list[str] | None, country: str) -> dict:
    chosen = default_sites(country)
    for entry in entries or []:
        site, _, mode = entry.partition("=")
        site, mode = site.strip().lower(), (mode.strip().lower() or "assisted")
        if not site:
            raise SetupError(f'--site "{entry}" has no site name.')
        if mode not in config.SITE_MODES:
            raise SetupError(f'--site "{entry}": the mode must be one of {", ".join(config.SITE_MODES)}.')
        chosen[site] = mode
    return chosen


def write_site(a) -> dict:
    """Switch one job site on or off, or change how it applies, in preferences.json."""
    target = config.config_dir() / "preferences.json"
    if not target.exists():
        raise SetupError("There is no preferences.json yet; run onboard.py preferences first.")
    if a.mode not in config.SITE_MODES:
        raise SetupError(f"--mode must be one of {', '.join(config.SITE_MODES)}.")
    prefs = json.loads(target.read_text(encoding="utf-8"))
    _keep_copy(target)
    prefs.setdefault("sites", {})[a.site.strip().lower()] = a.mode
    config._write(target, prefs)
    return {"sites": prefs["sites"]}


def build_search(preset_name: str, profile: dict, resume: str, want: list[str]) -> tuple[dict, dict]:
    """A search profile from a preset narrowed to the resume. Returns (profile, report)."""
    available = presets()
    if preset_name != "none" and preset_name not in available:
        raise SetupError(f"No preset named '{preset_name}'. Choose from: {', '.join(available)}, or none.")
    base = available.get(preset_name) or {
        "titles": {"strong": [], "related": [], "base": [], "exclude": []}, "keywords": {}, "vocabulary": [],
        "source_tags": {}, "min_pre_score": 45, "max_experience_gap_years": 3}
    years = profile.get("experience_years") or 0
    band = seniority_band(years)
    titles = {k: list(base["titles"].get(k, [])) for k in ("strong", "related", "base", "exclude")}

    # the role the user holds and the roles they asked for become target titles;
    # a role they held before is kept as an adjacent title if no list would match it
    def plain(items):
        return list(dict.fromkeys(t for t in (plain_title(t, band["strip"]) for t in items) if len(t) > 2))

    wanted, past = plain([*want, *_wanted_titles(profile)]), plain(_past_titles(profile))
    own = list(dict.fromkeys([*wanted, *past]))
    listed = TitleFilter({"titles": {**titles, "exclude": []}})
    added = [t for t in wanted if listed.level(t) != 3]
    titles["strong"] += added
    adjacent = [t for t in past if t not in wanted and listed.level(t) == 0]
    titles["related"] += adjacent
    if preset_name == "none":
        heads = [t.split()[-1] for t in own if len(t.split()) > 1 and len(t.split()[-1]) > 3]
        titles["base"] = list(dict.fromkeys(heads))
    # an exclude term must never hide a title the user holds or asked for
    titles["exclude"] = list(dict.fromkeys(titles["exclude"] + band["exclude"]))
    removed = [term for term in titles["exclude"] if any(_any([term]).search(t) for t in own)]
    titles["exclude"] = [t for t in titles["exclude"] if t not in removed]

    # keywords: the preset's skills the resume mentions, then the profile's other skills
    text = f"{resume}\n{json.dumps(profile.get('skills') or [], ensure_ascii=False)}".lower()
    keywords: dict[str, float] = {}
    vocabulary: list[list[str]] = []
    left_out = []
    for group in base.get("vocabulary", []):
        key = group[0].lower()
        if _said(group, text):
            keywords[key] = base["keywords"].get(key, 2)
        else:
            left_out.append(group[0])
        vocabulary.append(group)
    covered = _any([term for group in vocabulary for term in group])
    skills = profile.get("skills") or []
    if isinstance(skills, dict):
        skills = [s for items in skills.values() for s in (items if isinstance(items, list) else [items])]
    from_profile = []
    for skill in skills:
        if isinstance(skill, str) and 1 < len(skill.strip()) <= 40 and not (covered and covered.fullmatch(skill.strip())):
            if skill.strip().lower() not in keywords:
                keywords[skill.strip().lower()] = PROFILE_SKILL_WEIGHT
                vocabulary.append([skill.strip()])
                from_profile.append(skill.strip())
    total = sum(keywords.values())
    full_marks = max(6, min(30, round(total * 0.45)))

    meta = config.resume_meta()
    search = {
        "_note": "The search profile: what to look for. Search terms, not claims about the user. "
                 "Check a change with scripts/preview.py before relying on it.",
        "config_version": config.CONFIG_VERSION,
        "generated_from": {"resume_sha256": meta.get("sha256"), "preset": preset_name,
                           "date": dt.date.today().isoformat(), "confirmed": False},
        "titles": titles,
        "seniority": {k: band[k] for k in ("target", "stretch", "below")},
        "keywords": keywords,
        "keyword_full_marks": full_marks,
        "review_min_weight": max(3, round(full_marks / 2)),
        "vocabulary": vocabulary,
        "source_tags": base.get("source_tags", {}),
        "min_pre_score": base.get("min_pre_score", 45),
        "max_experience_gap_years": base.get("max_experience_gap_years", 3),
        # plain search phrases for sites that are searched like a person would (LinkedIn, Naukri)
        "site_queries": site_queries(want, profile),
    }
    report = {
        "preset": preset_name, "seniority_band": band["name"], "experience_years": years,
        "target_titles_added": added, "adjacent_titles_added": adjacent, "exclude_terms_removed": removed,
        "keywords": len(keywords), "keywords_from_profile": from_profile, "keyword_full_marks": full_marks,
        "preset_skills_not_in_resume": left_out,
        "review": ["Raise the weight of the user's core skills to 5 and lower passing mentions to 1.",
                   "Read titles.exclude against the roles the user wants.",
                   "Then: config.py validate, and preview.py to see what this keeps and drops."],
    }
    if not resume:
        report["warning"] = "data/resume.txt is missing, so keywords came from the profile's skills only."
    if not keywords:
        report["warning"] = "No keywords were found. Add the user's skills to keywords before searching."
    return search, report


def write_search(a) -> dict:
    cfg = config.load(a.campaign, need=("profile",))
    target = config.config_dir() / "searches" / f"{a.campaign}.json"
    kept = _guard(target, a.force)
    search, report = build_search(a.preset, cfg.profile, _resume_text(), a.want or [])
    checker = config._Checker()
    config.check_search(config._with_defaults(search, config.SEARCH_DEFAULTS), checker, f"searches/{a.campaign}.json")
    if checker.errors:
        raise SetupError("The generated search profile is not valid: "
                         + "; ".join(f"{e['key']} {e['problem']}" for e in checker.errors))
    config._write(target, search)
    return {"written": f"searches/{a.campaign}.json", "replaced_copy": kept, **report,
            "warnings": [w["problem"] for w in checker.warnings]}


# ---------------------------------------------------------------- status

def status(campaign: str = "default") -> dict:
    folder = config.config_dir()
    have = {name: (folder / name).exists() for name in
            ("preferences.json", "profile.json", f"searches/{campaign}.json", "answers.json")}
    steps = [{"step": "resume read", "done": bool(config.resume_meta()) and (db.DATA / "resume.txt").exists(),
              "how": 'resume.py --resume "<path>"'},
             {"step": "profile written", "done": have["profile.json"],
              "how": "write config/profile.json from data/resume.txt, facts only"},
             {"step": "preferences written", "done": have["preferences.json"],
              "how": "ask the user, then onboard.py preferences ..."},
             {"step": "search profile written", "done": have[f"searches/{campaign}.json"],
              "how": "onboard.py presets, then onboard.py search --preset <name>"}]
    valid = confirmed = False
    problems: list = []
    if all(s["done"] for s in steps[1:]):
        result = config.validate(campaign)
        valid, problems = result["ok"], result["errors"]
        made = config.load(campaign).search.get("generated_from") or {}
        confirmed = valid and made.get("confirmed") is not False
    steps.append({"step": "config valid", "done": valid, "how": "config.py validate, and fix every error"})
    steps.append({"step": "search confirmed by the user", "done": confirmed,
                  "how": "preview.py, adjust with the user, then preview.py --confirm"})
    todo = next((s for s in steps if not s["done"]), None)
    return {"campaign": campaign, "ready": todo is None, "steps": steps,
            "next": f"{todo['step']}: {todo['how']}" if todo else "Setup is complete.", "errors": problems}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="First-time setup: write the config files from answers")
    sub = ap.add_subparsers(dest="command", required=True)

    s = sub.add_parser("status", help="what setup has done and what is next")
    s.add_argument("--campaign", default="default")

    p = sub.add_parser("preferences", help="write config/preferences.json")
    p.add_argument("--country", required=True, help="the country the user lives and works in")
    p.add_argument("--city", action="append", metavar='"Name" or "Name=spelling,spelling"',
                   help="a city the user would work in; repeat in order of preference")
    p.add_argument("--remote", choices=("first", "last", "no"), default="first",
                   help="remote roles: preferred over the cities, after them, or not wanted")
    p.add_argument("--currency", help="three-letter code for salary figures, e.g. EUR")
    p.add_argument("--salary-period", choices=("year", "month", "week", "day", "hour"), default="year")
    p.add_argument("--current-salary", type=float)
    p.add_argument("--expected-salary", type=float)
    p.add_argument("--notice-days", type=int)
    p.add_argument("--mail", metavar="ADDRESS", help="mailbox to read replies from (optional)")
    p.add_argument("--mail-host", help="IMAP server, needed when the provider is not a well-known one")
    p.add_argument("--block", action="append", metavar="COMPANY", help="never apply here; repeatable")
    p.add_argument("--wish", action="append", metavar="COMPANY", help="a company the user would love; repeatable")
    p.add_argument("--discreet", action=argparse.BooleanOptionalAction, default=True,
                   help="the user is searching quietly, for example while employed")
    p.add_argument("--min-score", type=int, default=70)
    p.add_argument("--max-per-run", type=int, default=10)
    p.add_argument("--max-age-days", type=int, default=21)
    p.add_argument("--site", action="append", metavar="SITE=MODE",
                   help="a job site and how to apply there (assisted, approve or off), e.g. naukri=approve; "
                        "default: linkedin=assisted, plus naukri=approve in India")
    p.add_argument("--force", action="store_true")

    t = sub.add_parser("site", help="switch a job site on or off, or change how it applies, in preferences")
    t.add_argument("--site", required=True, help="linkedin, naukri, or another site's name")
    t.add_argument("--mode", required=True, choices=config.SITE_MODES)

    sub.add_parser("presets", help="list the shipped search presets, best fit first")

    g = sub.add_parser("search", help="write a search profile from a preset and the resume")
    g.add_argument("--preset", required=True, help="a name from `presets`, or none")
    g.add_argument("--campaign", default="default")
    g.add_argument("--want", action="append", metavar="TITLE", help="a role the user wants; repeatable")
    g.add_argument("--force", action="store_true")

    a = ap.parse_args()
    try:
        out = {"status": lambda: status(a.campaign), "preferences": lambda: write_preferences(a),
               "presets": list_presets, "search": lambda: write_search(a),
               "site": lambda: write_site(a)}[a.command]()
    except (SetupError, config.ConfigError) as e:
        print(json.dumps({"error": str(e)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
