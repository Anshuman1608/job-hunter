"""Pins the rule-based filters and the pre-score."""
from __future__ import annotations

import json

import pytest

import helpers


@pytest.fixture
def matching(data_dir):
    import matching
    return matching


@pytest.fixture
def cfg(data_dir, monkeypatch):
    """The test persona. Its files are v1 files, so this also exercises the compatibility mapping."""
    monkeypatch.setenv("JOB_HUNTER_CONFIG", str(helpers.CONFIG))
    import config
    return config.load()


@pytest.fixture
def prefs(cfg):
    return cfg.prefs


@pytest.fixture
def search(cfg):
    return cfg.search


@pytest.mark.parametrize("title, level", [
    ("Senior AI Engineer", 3), ("Machine Learning Engineer", 3), ("Staff ML Engineer", 3), ("Prompt Engineer", 3),
    ("Platform Engineer", 2), ("Solutions Architect", 2), ("Forward Deployed Engineer", 2), ("Founding Engineer", 2),
    ("Software Engineer", 1), ("Backend Developer", 1), ("Fullstack Engineer (Python)", 1),
    ("Member of Technical Staff", 1), ("SDE-2", 1),
    ("Engineering Manager", 0), ("Java Developer", 0), ("AI Research Scientist", 0), ("Data Scientist", 0),
    ("Product Designer", 0), ("Accountant", 0), ("Senior Software Engineer, Security", 0), ("Head of AI", 0),
    ("AI Engineer Intern", 0), ("", 0),
])
def test_title_levels(matching, search, title, level):
    assert matching.TitleFilter(search).level(title) == level


def test_title_explains_itself(matching, search):
    titles = matching.TitleFilter(search)
    assert titles.explain("Engineering Manager") == (0, "excluded", "manager")
    assert titles.explain("Senior AI Engineer") == (3, "matched", "ai")
    assert titles.explain("Chef") == (0, "unmatched", "")


def test_title_terms_match_whole_words_only(matching, search):
    titles = matching.TitleFilter(search)
    assert titles.level("Mail Engineer") == 1             # "ai" inside "Mail" is not the AI term
    assert titles.level("Email Platform Engineer") == 2


def test_v1_title_filters_in_preferences_extend_and_allow(matching):
    import config
    old_prefs = {"title_filters": {"allow": ["java"], "strong": ["search"], "exclude": ["python"]}}
    titles = matching.TitleFilter(config.legacy_search(old_prefs, {}))
    assert titles.level("Java Developer") == 1            # un-excluded
    assert titles.level("Search Engineer") == 3           # added as a strong term
    assert titles.level("Python Developer") == 0          # added to the exclude list


@pytest.mark.parametrize("args, expected", [
    (("Bangalore, India",), (2, "Bengaluru", 12, "")),
    (("Mumbai / Pune",), (3, "Hyderabad / Pune", 8, "")),                     # best-priority tier wins
    (("Hyderabad; Remote",), (3, "Hyderabad / Pune", 8, "")),                 # a named city beats "remote"
    (("Remote", True, "Worldwide"), (1, "Remote", 15, "remote, open to India")),
    (("Remote, APAC", True, ""), (1, "Remote", 15, "remote, open to India")),
    (("Remote - India",), (1, "Remote", 15, "remote, open to India")),
    (("Remote (India)", False, ""), (1, "Remote", 15, "remote, open to India")),
    (("Remote", True, ""), (1, "Remote", 15, "remote, region not stated - check eligibility")),
    (("India",), (4, "Mumbai", 5, "India, city not stated")),
    (("Hybrid - India",), (4, "Mumbai", 5, "India, city not stated")),
    (("Remote", True, "USA only"), None),
    (("Remote", True, "Europe"), None),
    (("London", True, "London"), None),
    (("New York or Remote",), None),
    (("Berlin, Germany",), None),
    (("",), None),
])
def test_location_classification(matching, prefs, args, expected):
    got = matching.LocationMatcher(prefs).classify(*args)
    if expected is None:
        assert got is None
    else:
        assert (got["priority"], got["label"], got["score"], got["note"]) == expected


@pytest.mark.parametrize("text, years", [
    ("5+ years of experience", 5),
    ("3-5 years of professional experience", 3),
    ("7 to 10 years of relevant work experience", 7),
    ("at least 8 yrs exp", 8),
    ("10 years experience. Also 2 years of experience with Go", 2),   # the smallest figure counts
    ("founded 30 years ago", None),
    ("5 years. Experience", None),                                     # does not cross a sentence
    ("0 years of experience", None),
    ("", None),
])
def test_required_years(matching, text, years):
    assert matching.required_years(text) == years


def test_pre_score_parts(matching, search):
    scorer = matching.PreScorer(search, 6)
    remote = {"score": 15, "note": ""}

    # title 35 + skills round(40 * 15 / 30) = 20 + location 15 + senior 10
    assert scorer.score("Senior AI Engineer", "python llm rag", 3, remote) == \
        {"score": 80, "hits": 3, "weight": 15, "years_required": None, "notes": ""}
    # title 15 + skills 0 + location 15 + staff 5
    assert scorer.score("Staff Engineer", "", 1, remote)["score"] == 35
    # "II" counts as senior; one keyword of weight 5 gives round(40 * 5 / 30) = 7
    assert scorer.score("Python Engineer II", "nothing", 1, remote)["score"] == 47
    # the skills part is capped at 40
    full = scorer.score("AI Engineer", "python llm rag agents generative ai langchain fastapi react postgresql aws",
                        3, remote)
    assert full["score"] == 35 + 40 + 15 + 7 and full["hits"] == 10
    # the location part is the tier's score, and its note is carried through
    low = scorer.score("Engineer", "", 1, {"score": 8, "note": "remote, open to India"})
    assert low["score"] == 15 + 0 + 8 + 7 and low["notes"] == "remote, open to India"


def test_pre_score_experience(matching, search):
    scorer = matching.PreScorer(search, 6)               # the persona has 6 years
    remote = {"score": 15, "note": ""}

    # two years above: seniority 7 drops by 4
    over = scorer.score("Software Engineer", "8 years of experience", 1, remote)
    assert over == {"score": 15 + 0 + 15 + 3, "hits": 0, "weight": 0, "years_required": 8,
                    "notes": "asks for 8+ years"}
    # more than max_experience_gap_years (3) above: not scored at all
    assert scorer.score("Engineer", "10 years of experience", 1, remote) is None
    # at or below the persona's years: no penalty, but the note is still recorded
    under = scorer.score("Engineer", "4 years of experience", 1, remote)
    assert under["score"] == 15 + 0 + 15 + 7 and under["notes"] == "asks for 4+ years"


# ---------------------------------------------------------------- beyond the v1 persona

def persona(name, monkeypatch):
    monkeypatch.setenv("JOB_HUNTER_CONFIG", str(helpers.FIXTURES / "personas" / name))
    import config
    return config.load()


@pytest.mark.parametrize("args, expected", [
    (("Berlin, Germany",), (2, "Berlin", "")),
    (("München",), (3, "Munich / Hamburg", "")),
    (("Remote", True, "Europe"), (1, "Remote", "remote, open to Germany")),
    (("Remote", True, "EMEA"), (1, "Remote", "remote, open to Germany")),
    (("Remote - DACH",), (1, "Remote", "remote, open to Germany")),
    (("Remote", True, "Worldwide"), (1, "Remote", "remote, open to Germany")),
    (("Remote", True, ""), (1, "Remote", "remote, region not stated - check eligibility")),
    (("Deutschland",), (4, "Rest of Germany", "Germany, city not stated")),      # country_only_tier
    (("Remote", True, "USA only"), None),
    (("Remote - India",), None),                                                 # what v1 kept, this persona drops
    (("Bangalore, India",), None),
    (("Paris, France",), None),
])
def test_location_for_a_candidate_in_germany(matching, monkeypatch, args, expected):
    got = matching.LocationMatcher(persona("java_germany", monkeypatch).prefs).classify(*args)
    assert (got and (got["priority"], got["label"], got["note"])) == expected


@pytest.mark.parametrize("args, expected", [
    (("New York, NY",), (2, "New York", "")),
    (("Remote - US",), (1, "Remote", "remote, open to United States")),
    (("Remote", True, "North America"), (1, "Remote", "remote, open to United States")),
    (("United States",), (4, "Other US cities", "United States, city not stated")),
    (("Remote", True, "Europe"), None),
    (("London, UK",), None),
])
def test_location_for_a_candidate_in_the_united_states(matching, monkeypatch, args, expected):
    got = matching.LocationMatcher(persona("pm_us", monkeypatch).prefs).classify(*args)
    assert (got and (got["priority"], got["label"], got["note"])) == expected


def test_titles_follow_the_search_profile_not_the_code(matching, monkeypatch):
    java = matching.TitleFilter(persona("java_germany", monkeypatch).search)
    assert java.level("Senior Java Developer") == 3          # v1 excluded every Java title
    assert java.level("Senior AI Engineer") == 0             # and ranked this one highest
    pm = matching.TitleFilter(persona("pm_us", monkeypatch).search)
    assert pm.level("Senior Product Manager") == 3           # v1 excluded every manager title
    assert pm.level("Product Engineer") == 0


def test_seniority_words_come_from_the_search_profile(matching):
    scorer = matching.PreScorer({"seniority": {"target": ["senior"], "stretch": ["principal"], "below": ["junior"]}}, 5)
    place = {"score": 0, "note": ""}
    points = lambda title: scorer.score(title, "", 1, place)["score"] - 15
    assert (points("Senior Engineer"), points("Principal Engineer"), points("Junior Engineer"), points("Engineer")) == \
        (10, 5, 3, 7)


@pytest.mark.parametrize("entry, company, blocked", [
    ("Acme", "Acme", True), ("Acme", "ACME Inc.", True), ("Acme", "Acme, LLC", True), ("acme inc", "Acme", True),
    ("Acme", "Acme Robotics", False),            # v1 blocked this by accident
    ("Meta", "Metabase", False),
    ("acme*", "Acme Robotics", True), ("*acme*", "The Acme Group", True), ("*Okta*", "Okta", True),
    ("Pure Storage", "PureStorage", True), ("", "Anything", False),
])
def test_blocklist_matches_whole_names(matching, entry, company, blocked):
    assert matching.Blocklist([entry]).blocks(company) is blocked
