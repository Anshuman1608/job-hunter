"""Cheap, rule-based filtering and pre-scoring of job postings.

This trims thousands of postings to a short list. The final 0-100 match score is given
by Claude after reading the description (see the skill's reference/scoring.md).

Nothing about a field of work or a country is fixed here. The title lists, keywords and
seniority words come from the search profile (config/searches/<name>.json), and where the
candidate can work comes from the home block in preferences.json.
"""
from __future__ import annotations

import fnmatch
import re


def _any(terms: list[str]) -> re.Pattern | None:
    """One pattern matching any of the terms as whole words, longest first. None for an empty list."""
    if not terms:
        return None
    body = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])", re.I)


def _find(pattern: re.Pattern | None, text: str):
    return pattern.search(text) if pattern else None


# ---------------------------------------------------------------- titles

class TitleFilter:
    """Sorts a title into a level using the search profile's title lists.

    0 = not wanted, 1 = general title, 2 = adjacent title, 3 = target title.
    """

    def __init__(self, search: dict):
        titles = search.get("titles") or {}
        self.strong = _any(titles.get("strong", []))
        self.related = _any(titles.get("related", []))
        self.base = _any(titles.get("base", []))
        self.exclude = _any(titles.get("exclude", []))

    def explain(self, title: str) -> tuple[int, str, str]:
        """(level, reason, term). reason is 'excluded', 'unmatched' or 'matched'."""
        if not title:
            return 0, "unmatched", ""
        hit = _find(self.exclude, title)
        if hit:
            return 0, "excluded", hit.group(0).lower()
        for level, pattern in ((3, self.strong), (2, self.related), (1, self.base)):
            hit = _find(pattern, title)
            if hit:
                return level, "matched", hit.group(0).lower()
        return 0, "unmatched", ""

    def level(self, title: str) -> int:
        return self.explain(title)[0]


# ---------------------------------------------------------------- locations

REMOTE_WORDS = ["remote", "work from home", "wfh", "anywhere", "distributed", "home based", "home-based"]
FILLER_WORDS = ["in", "hybrid", "onsite", "on-site", "office", "or", "and", "only", "full time", "full-time",
                "location", "locations", "multiple", "based"]
_REMOTE = _any(REMOTE_WORDS)


class LocationMatcher:
    """Maps a posting's location text to a priority tier from preferences.json.

    home.work_regions lists the words that mean the candidate may apply to a remote role
    (their country, "worldwide", their region). home.country_names are the names of their
    own country, used when a posting names the country and no city.
    """

    def __init__(self, prefs: dict):
        self.tiers = []
        tiers = sorted(prefs["locations"]["tiers"], key=lambda t: t["priority"])
        for t in tiers:
            cities = [m for m in t["match"] if not _REMOTE.search(m)]
            self.tiers.append((t, _any(cities)))
        self.remote_tier = next((t for t in tiers if any(_REMOTE.search(m) for m in t["match"])), None)

        home = prefs.get("home") or {}
        self.country = home.get("country") or ""
        names = home.get("country_names") or ([self.country.lower()] if self.country else [])
        self._home = _any(names)
        self._open = _any(home.get("work_regions") or names)
        self._noise = _any(REMOTE_WORDS + names + FILLER_WORDS)
        wanted = home.get("country_only_tier")
        self.country_tier = next((t for t in tiers if t["priority"] == wanted), tiers[-1])

    def classify(self, location: str, remote: bool = False, region: str = "") -> dict | None:
        """Returns {priority, label, score, note} or None when the job is outside every tier."""
        text = f"{location} {region}".lower()
        for tier, pattern in self.tiers:  # best priority first
            if _find(pattern, text):
                return self._hit(tier, "")
        letters_left = re.sub(r"[^a-z]", "", self._noise.sub(" ", text))
        if (remote or _REMOTE.search(text)) and self.remote_tier:
            if _find(self._open, text):
                return self._hit(self.remote_tier, f"remote, open to {self.country}")
            if not letters_left:
                return self._hit(self.remote_tier, "remote, region not stated - check eligibility")
            return None  # remote, but restricted to somewhere else
        if _find(self._home, text) and not letters_left:
            return self._hit(self.country_tier, f"{self.country}, city not stated")
        return None

    @staticmethod
    def _hit(tier: dict, note: str) -> dict:
        return {"priority": tier["priority"], "label": tier["label"],
                "score": tier["location_score"], "note": note}


# ---------------------------------------------------------------- blocklist

_COMPANY_SUFFIXES = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|gmbh|ag|corp|corporation|co|company|plc|pvt|private|sa|bv|oy|ab)\b\.?", re.I)


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9*]+", "", (text or "").lower())


class Blocklist:
    """Company names never to apply to.

    An entry matches a whole company name, ignoring case, punctuation and legal suffixes
    ("Acme" blocks "Acme Inc." but not "Acme Robotics"). Use * for anything: "acme*".
    """

    def __init__(self, entries: list[str]):
        self.exact: set[str] = set()
        self.patterns: list[str] = []
        for entry in entries or []:
            if "*" in entry:
                self.patterns.append(_squash(entry))
            else:
                self.exact |= {_squash(entry), _squash(_COMPANY_SUFFIXES.sub(" ", entry))}
        self.exact.discard("")

    def blocks(self, company: str) -> bool:
        names = {_squash(company), _squash(_COMPANY_SUFFIXES.sub(" ", company or ""))}
        if names & self.exact:
            return True
        return any(fnmatch.fnmatchcase(name, p) for p in self.patterns for name in names if name)


# ---------------------------------------------------------------- experience

_YEARS = re.compile(
    r"(\d{1,2})\s*\+?\s*(?:(?:-|–|—|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)[^.\n]{0,60}?(?:experience|exp\b)", re.I)


def required_years(description: str) -> int | None:
    """Smallest 'N years of experience' figure in the description, if any."""
    found = [int(m.group(1)) for m in _YEARS.finditer(description or "") if 0 < int(m.group(1)) <= 25]
    return min(found) if found else None


# ---------------------------------------------------------------- pre-score

class PreScorer:
    """0-100: title relevance 35, skills overlap 40, location 15, seniority 10."""

    TITLE_POINTS = {3: 35, 2: 25, 1: 15, 0: 0}     # 0 is a title no list matched, kept for review

    def __init__(self, search: dict, experience_years: float = 0):
        self.keywords = [(re.compile(rf"(?<![a-z0-9]){re.escape(k.lower())}(?![a-z0-9])"), w)
                         for k, w in (search.get("keywords") or {}).items()]
        self.full_marks = search.get("keyword_full_marks") or 30
        self.years = experience_years or 0
        self.max_gap = search.get("max_experience_gap_years", 3)
        seniority = search.get("seniority") or {}
        self._target = _any(seniority.get("target", []))
        self._stretch = _any(seniority.get("stretch", []))
        self._below = _any(seniority.get("below", []))

    def keyword_weight(self, title: str, description: str) -> tuple[int, float]:
        """(number of keywords found, their summed weight) in the title and description."""
        text = f"{title}\n{description}".lower()
        hits = [w for p, w in self.keywords if p.search(text)]
        return len(hits), sum(hits)

    def score(self, title: str, description: str, title_level: int, location: dict) -> dict | None:
        """Returns {score, hits, weight, years_required, notes} or None when the job needs far more experience."""
        years = required_years(description)
        if years is not None and years > self.years + self.max_gap:
            return None
        hits, weight = self.keyword_weight(title, description)
        skills = min(40, round(40 * weight / self.full_marks))
        title_pts = self.TITLE_POINTS[title_level]
        if _find(self._stretch, title):
            seniority = 5
        elif _find(self._target, title):
            seniority = 10
        elif _find(self._below, title):
            seniority = 3
        else:
            seniority = 7
        if years is not None and years > self.years:
            seniority = max(0, seniority - 2 * round(years - self.years))
        notes = [n for n in (location["note"], f"asks for {years}+ years" if years else "") if n]
        return {"score": title_pts + skills + location["score"] + seniority,
                "hits": hits, "weight": weight, "years_required": years, "notes": "; ".join(notes)}
