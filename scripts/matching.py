"""Cheap, rule-based filtering and pre-scoring of job postings.

This trims thousands of postings to a short list. The final 0-100 match score is given
by Claude after reading the description (see skill/reference/scoring.md).
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- titles

TITLE_STRONG = ["gen ai", "genai", "generative", "llm", "llms", "agentic", "agent", "agents", "ai", "ml",
                "machine learning", "applied ai", "nlp", "rag", "mlops", "llmops", "prompt", "copilot"]
TITLE_MID = ["architect", "platform", "forward deployed", "solutions engineer", "solution engineer",
             "founding", "developer tools", "devtools", "developer experience", "developer productivity"]
TITLE_BASE = ["software", "backend", "back-end", "back end", "full stack", "fullstack", "full-stack", "python",
              "sde", "swe", "member of technical staff", "mts", "engineer", "developer"]
TITLE_EXCLUDE = [
    "intern", "internship", "trainee", "apprentice", "director", "vp", "vice president", "head of", "head",
    "principal", "distinguished", "fellow", "manager", "sales", "account", "recruiter", "recruiting",
    "marketing", "designer", "support", "success", "legal", "counsel", "finance", "accountant", "hr",
    "people", "writer", "android", "ios", "mobile", "hardware", "firmware", "embedded", "electrical",
    "mechanical", "network", "security", "sre", "site reliability", "reliability", "qa", "quality", "test",
    "sdet", "analyst", "salesforce", "sap", "java", "golang", "rust", "c++", ".net", "php", "ruby", "scala",
    "devops", "dba", "database", "research scientist", "researcher", "data scientist", "data engineer",
    "technician", "operations", "compliance", "program manager", "product manager", "customer",
    "partner", "evangelist", "advocate", "trainer", "tutor", "annotator", "linguist", "policy",
]


def _any(terms: list[str]) -> re.Pattern:
    body = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])", re.I)


class TitleFilter:
    def __init__(self, prefs: dict):
        extra = prefs.get("title_filters") or {}
        self.strong = _any(TITLE_STRONG + extra.get("strong", []))
        self.mid = _any(TITLE_MID + extra.get("mid", []))
        self.base = _any(TITLE_BASE + extra.get("base", []))
        allowed = {t.lower() for t in extra.get("allow", [])}
        self.exclude = _any([t for t in TITLE_EXCLUDE + extra.get("exclude", []) if t not in allowed])

    def level(self, title: str) -> int:
        """0 = not relevant, 1 = general engineering, 2 = platform/architect, 3 = AI-specific."""
        if not title or self.exclude.search(title):
            return 0
        if self.strong.search(title):
            return 3
        if self.mid.search(title):
            return 2
        return 1 if self.base.search(title) else 0


# ---------------------------------------------------------------- locations

REMOTE_WORDS = ["remote", "work from home", "wfh", "anywhere", "distributed", "home based", "home-based"]
_REMOTE = _any(REMOTE_WORDS)
_INDIA_OK = _any(["india", "worldwide", "world wide", "anywhere", "global", "apac", "asia", "asia pacific",
                  "international", "all countries"])
_INDIA = _any(["india"])
_NOISE = _any(REMOTE_WORDS + ["india", "in", "hybrid", "onsite", "on-site", "office", "or", "and", "only",
                              "full time", "full-time", "location", "locations", "multiple", "based"])


class LocationMatcher:
    """Maps a posting's location text to a priority tier from preferences.json."""

    def __init__(self, prefs: dict):
        self.tiers = []
        tiers = sorted(prefs["locations"]["tiers"], key=lambda t: t["priority"])
        for t in tiers:
            cities = [m for m in t["match"] if not _REMOTE.search(m)]
            self.tiers.append((t, _any(cities) if cities else None))
        self.remote_tier = next((t for t in tiers if any(_REMOTE.search(m) for m in t["match"])), None)
        self.last_tier = tiers[-1]

    def classify(self, location: str, remote: bool = False, region: str = "") -> dict | None:
        """Returns {priority, label, score, note} or None when the job is outside every tier."""
        text = f"{location} {region}".lower()
        for tier, pattern in self.tiers:  # best priority first
            if pattern and pattern.search(text):
                return self._hit(tier, "")
        letters_left = re.sub(r"[^a-z]", "", _NOISE.sub(" ", text))
        if (remote or _REMOTE.search(text)) and self.remote_tier:
            if _INDIA_OK.search(text):
                return self._hit(self.remote_tier, "remote, open to India")
            if not letters_left:
                return self._hit(self.remote_tier, "remote, region not stated - check eligibility")
            return None  # remote, but restricted to somewhere else
        if _INDIA.search(text) and not letters_left:
            return self._hit(self.last_tier, "India, city not stated")
        return None

    @staticmethod
    def _hit(tier: dict, note: str) -> dict:
        return {"priority": tier["priority"], "label": tier["label"],
                "score": tier["location_score"], "note": note}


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

    def __init__(self, profile: dict, prefs: dict):
        self.keywords = [(re.compile(rf"(?<![a-z0-9]){re.escape(k.lower())}(?![a-z0-9])"), w)
                         for k, w in profile.get("keywords", {}).items()]
        self.full_marks = profile.get("keyword_full_marks", 30)
        self.years = profile.get("experience_years", 0)
        self.max_gap = prefs.get("max_experience_gap_years", 3)
        self._senior = _any(["senior", "sr", "lead", "ii", "iii", "2", "3", "sde2", "sde3", "sde-2", "sde-3"])
        self._staff = _any(["staff"])

    def score(self, title: str, description: str, title_level: int, location: dict) -> dict | None:
        """Returns {score, hits, years_required, notes} or None when the job needs far more experience."""
        years = required_years(description)
        if years is not None and years > self.years + self.max_gap:
            return None
        text = f"{title}\n{description}".lower()
        hits = [(p.pattern, w) for p, w in self.keywords if p.search(text)]
        weight = sum(w for _, w in hits)
        skills = min(40, round(40 * weight / self.full_marks))
        title_pts = {3: 35, 2: 25, 1: 15}[title_level]
        if self._staff.search(title):
            seniority = 5
        elif self._senior.search(title):
            seniority = 10
        else:
            seniority = 7
        if years is not None and years > self.years:
            seniority = max(0, seniority - 2 * round(years - self.years))
        notes = [n for n in (location["note"], f"asks for {years}+ years" if years else "") if n]
        return {"score": title_pts + skills + location["score"] + seniority,
                "hits": len(hits), "years_required": years, "notes": "; ".join(notes)}
