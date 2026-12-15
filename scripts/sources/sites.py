"""Job sites the user signs in to: LinkedIn and Naukri.

These are not public feeds. Their search pages are read in the user's own browser window
(the Playwright MCP server, signed in with the user's own account), at the pace of a person
reading them, and the job cards on the page are turned into postings here. Nothing in this
module contacts the sites itself.

    search_urls(site, cfg)    the search pages to open, built from the user's own config
    normalize(site, card)     one job card, as read from a search page, in the shape of common.job
    extractor(name)           the page script that reads the cards (passed to browser_evaluate)
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from urllib.parse import quote, quote_plus, urlencode, urlsplit, urlunsplit

from .common import job

EXTRACT = Path(__file__).with_name("extract")

SITES = {
    "linkedin": {
        "label": "LinkedIn", "domain": "linkedin.com", "default_mode": "assisted",
        "extractors": {"search": "linkedin_search.js", "job": "job_page.js"},
        "note": "LinkedIn's user agreement does not allow automated access. Keep it 'assisted' (you click "
                "the final button) and read only a few search pages a day.",
    },
    "naukri": {
        "label": "Naukri", "domain": "naukri.com", "default_mode": "approve",
        "countries": ["india"],
        "extractors": {"search": "naukri_search.js", "job": "job_page.js"},
        "note": "Naukri's terms also restrict automated access. With 'approve' Claude clicks Apply only after "
                "Claude Code asks you; with 'assisted' you click it yourself.",
    },
}

MAX_QUERIES = 4                # search phrases per site per run
MAX_PLACES = 3                 # locations per search phrase
_REMOTE = re.compile(r"\bremote\b|work from home|\bwfh\b|anywhere", re.I)
_SHORT_TERMS = {"ai", "ml", "ux", "ui", "qa", "pm", "hr", "it", "bi", "sre", "llm", "nlp", "cv"}


class SiteError(Exception):
    pass


def extractor(site: str, kind: str = "search") -> str:
    """The text of the page script that reads job cards (search) or one posting (job)."""
    if site not in SITES:
        raise SiteError(f"Unknown site '{site}'. Known: {', '.join(SITES)}.")
    return (EXTRACT / SITES[site]["extractors"][kind]).read_text(encoding="utf-8")


# ---------------------------------------------------------------- what to search for

def queries(cfg, limit: int = MAX_QUERIES) -> list[str]:
    """Search phrases: the search profile's site_queries, else the roles the user wants, else
    the longer wanted-title terms. Short fragments like "ai" make poor searches on their own."""
    search, profile = cfg.search, cfg.profile
    picked: list[str] = []

    def add(items):
        for item in items or []:
            text = re.sub(r"\s+", " ", str(item)).strip()
            if text and text.lower() not in (p.lower() for p in picked):
                picked.append(text)

    add(search.get("site_queries"))
    if not picked:
        add(profile.get("target_roles"))
        made = search.get("generated_from") if isinstance(search.get("generated_from"), dict) else {}
        add(made.get("want"))
    titles = search.get("titles") or {}
    if not picked:
        add([t for t in titles.get("strong", []) if " " in t.strip() or (len(t) > 4 and t.lower() not in _SHORT_TERMS)])
    if not picked:
        add([t for t in titles.get("related", []) if t.lower() not in _SHORT_TERMS])
    return picked[:limit]


def places(cfg, limit: int = MAX_PLACES) -> list[dict]:
    """Where to search, in the user's priority order: {label, where, remote}."""
    home = (cfg.prefs.get("home") or {}).get("country") or ""
    if home.lower() == "your country":
        home = ""
    out = []
    for tier in sorted(cfg.prefs["locations"]["tiers"], key=lambda t: t["priority"]):
        is_remote = any(_REMOTE.search(m) for m in tier["match"]) or _REMOTE.search(tier["label"] or "")
        if is_remote:
            out.append({"label": tier["label"], "where": home, "remote": True})
        else:
            out.append({"label": tier["label"], "where": tier["label"], "remote": False})
    return out[:limit]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _linkedin_experience(years: float) -> str:
    """LinkedIn's experience filter: 1 internship, 2 entry, 3 associate, 4 mid-senior, 5 director, 6 executive."""
    if years < 1:
        levels = (1, 2)
    elif years < 3:
        levels = (2, 3)
    elif years < 8:
        levels = (3, 4)
    elif years < 15:
        levels = (4, 5)
    else:
        levels = (5, 6)
    return ",".join(map(str, levels))


def linkedin_url(query: str, where: str, remote: bool, max_age_days: int, years: float | None,
                 easy_apply: bool = False) -> str:
    params = {"keywords": query, "location": where or "Worldwide", "sortBy": "DD",
              "f_TPR": f"r{max(1, int(max_age_days)) * 86400}"}
    if remote:
        params["f_WT"] = "2"
    if years is not None:
        params["f_E"] = _linkedin_experience(float(years))
    if easy_apply:
        params["f_AL"] = "true"
    return "https://www.linkedin.com/jobs/search/?" + urlencode(params, quote_via=quote)


def naukri_url(query: str, where: str, remote: bool, max_age_days: int, years: float | None) -> str:
    ages = [1, 3, 7, 15, 30]
    age = next((a for a in ages if a >= max_age_days), 30)
    if remote or not where:
        path = f"/{_slug(query)}-jobs"
        params = {"k": query}
    else:
        path = f"/{_slug(query)}-jobs-in-{_slug(where)}"
        params = {"k": query, "l": where}
    if years is not None:
        params["experience"] = str(int(years))
    params["jobAge"] = str(age)
    if remote:
        params["wfhType"] = "2"
    return "https://www.naukri.com" + path + "?" + urlencode(params, quote_via=quote_plus)


def enabled(cfg) -> dict[str, str]:
    """Sites to search: {site: mode} for every known site in preferences that is not off."""
    chosen = cfg.prefs.get("sites") or {}
    return {s: m for s, m in chosen.items() if s in SITES and m != "off"}


def search_urls(site: str, cfg, easy_apply: bool = False) -> list[dict]:
    if site not in SITES:
        raise SiteError(f"Unknown site '{site}'. Known: {', '.join(SITES)}.")
    years = cfg.profile.get("experience_years")
    age = cfg.prefs.get("max_posting_age_days") or 21
    out = []
    for q in queries(cfg):
        for p in places(cfg):
            if site == "linkedin":
                url = linkedin_url(q, p["where"], p["remote"], age, years, easy_apply)
            else:
                url = naukri_url(q, p["where"], p["remote"], age, years)
            out.append({"site": site, "query": q, "place": p["label"], "remote": p["remote"], "url": url})
    return out


# ---------------------------------------------------------------- reading cards

_JOB_ID = {
    "linkedin": re.compile(r"/jobs/view/(?:[^/?#]*?-)?(\d{6,})|currentJobId=(\d{6,})|jobPosting:(\d{6,})"),
    "naukri": re.compile(r"/job-listings-[^?#]*?-(\d{9,})"),
}


def canonical_url(site: str, url: str | None) -> str | None:
    """One address per posting, without tracking parameters, so the same job is stored once."""
    if not url:
        return None
    url = url.strip()
    if url.startswith("/"):
        url = f"https://www.{SITES[site]['domain']}{url}"
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not (host == SITES[site]["domain"] or host.endswith("." + SITES[site]["domain"])):
        return None
    if site == "linkedin":
        m = _JOB_ID["linkedin"].search(url)
        return f"https://www.linkedin.com/jobs/view/{next(g for g in m.groups() if g)}/" if m else None
    m = _JOB_ID["naukri"].search(parts.path)
    if not m:
        return None
    return urlunsplit(("https", "www.naukri.com", parts.path, "", ""))


def relative_date(text: str | None, today: dt.date) -> str | None:
    """'3 days ago', 'Just now', '2 weeks ago', '30+ Days Ago', or an ISO date, as YYYY-MM-DD."""
    if not text:
        return None
    s = str(text).strip().lower()
    m = re.match(r"\d{4}-\d{2}-\d{2}", s)
    if m:
        return m.group(0)
    if re.search(r"just now|today|few hours|hour|minute|second|moments?", s):
        return today.isoformat()
    if "yesterday" in s:
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*(day|week|month|year)", s)
    if not m:
        return None
    n = int(m.group(1))
    days = {"day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)] * n
    return (today - dt.timedelta(days=days)).isoformat()


def _clean(value, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def normalize(site: str, card: dict, today: dt.date | None = None) -> dict | None:
    """A job card read from a search page, as a posting. None when it lacks a title, company or link."""
    if site not in SITES or not isinstance(card, dict):
        return None
    today = today or dt.date.today()
    url = canonical_url(site, card.get("url"))
    title, company = _clean(card.get("title"), 200), _clean(card.get("company"), 200)
    if not (url and title and company):
        return None
    location = _clean(card.get("location"), 200)
    mode = _clean(card.get("work_mode"), 40)
    remote = bool(_REMOTE.search(f"{location} {mode}"))
    lines = []
    if card.get("experience"):
        lines.append(f"Experience: {_clean(card['experience'], 60)}")
    if mode:
        lines.append(f"Work mode: {mode}")
    if card.get("skills"):
        skills = card["skills"] if isinstance(card["skills"], list) else [card["skills"]]
        lines.append("Skills: " + ", ".join(_clean(s, 60) for s in skills if s))
    if card.get("easy_apply"):
        lines.append("Applies on the site itself (Easy Apply)." if site == "linkedin" else "Applies on the site itself.")
    snippet = _clean(card.get("description") or card.get("snippet"), 2000)
    if snippet:
        lines.append(snippet)
    lines.append("(From the search results only. Open the posting for the full description before scoring.)")
    return job(company=company, title=title, location=location or ("Remote" if remote else ""), url=url,
               source=site, description="\n".join(lines), remote=remote,
               region=location if remote else "",
               posted=relative_date(card.get("posted"), today),
               salary=_clean(card.get("salary"), 120) or None)
