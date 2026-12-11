"""Posting hygiene: closed, reopened, reposted and changed postings; fetch completeness;
salary parsing; the newer company-board sources; adding a company by its careers address."""
from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path

import pytest

import helpers
from helpers import run_cli

PERSONA = helpers.FIXTURES / "personas" / "java_germany"
DESCRIPTION = "We build payment services in Java and Spring Boot with Kafka and PostgreSQL. Microservices on Kubernetes."


def posting(n, title="Senior Java Engineer", url=None, description=DESCRIPTION, salary=None, location="Berlin, Germany"):
    return {"company": "Acme", "title": f"{title} {n}", "location": location, "remote": False, "region": "",
            "url": url or f"https://boards.greenhouse.io/acme/jobs/{n}", "source": "greenhouse",
            "description": description, "posted": "2026-12-01", "salary": salary}


class Board:
    """A fake Greenhouse board whose contents the test changes between searches."""

    def __init__(self):
        self.postings: list[dict] = []
        self.complete = True
        self.error = None
        self.calls = []

    def fetch(self, token, display, keep):
        from sources.common import Postings
        self.calls.append(token)
        if self.error:
            raise RuntimeError(self.error)
        kept = [dict(p) for p in self.postings if keep(p["title"], p["location"], p["remote"], p["region"])]
        return Postings(kept, complete=self.complete, live={p["url"] for p in self.postings})


@pytest.fixture
def world(data_dir, tmp_path):
    """A config folder with one company board, a fake board behind it, and helpers to search and query."""
    folder = tmp_path / "config"
    shutil.copytree(PERSONA, folder)
    (folder / "companies.json").write_text(json.dumps({"greenhouse": {"acme": "Acme"}}), encoding="utf-8")
    board = Board()

    class World:
        pass

    w = World()
    w.board, w.folder = board, folder

    def search(*argv):
        mod = importlib.import_module("search")
        mod.BOARDS, mod.ATS = {}, {"greenhouse": board.fetch}
        mod.ThreadPoolExecutor = helpers._SyncPool
        mod.as_completed = lambda tasks: list(tasks)
        code, summary = run_cli("search", *argv)
        assert code == 0, summary
        return summary

    def jobs():
        con = importlib.import_module("db").connect()
        try:
            return {r["title"]: dict(r) for r in con.execute("SELECT * FROM jobs ORDER BY id")}
        finally:
            con.close()

    def tracker(*argv, ok=True):
        code, out = run_cli("tracker", *argv)
        assert (code == 0) if ok else (code == 1 and "error" in out), out
        return out

    w.search, w.jobs, w.tracker = search, jobs, tracker
    return w


# ---------------------------------------------------------------- closed postings

def test_a_posting_is_closed_after_two_complete_fetches_without_it(world):
    world.board.postings = [posting(1), posting(2), posting(3)]
    first = world.search()
    assert first["new_jobs"] == 3 and first["closed"] == []
    assert {j["board"] for j in world.jobs().values()} == {"greenhouse:acme"}

    world.board.postings = [posting(1), posting(2)]
    assert world.search()["closed"] == []                                  # missing once: not yet
    gone = world.jobs()["Senior Java Engineer 3"]
    assert gone["missing_fetches"] == 1 and gone["closed_at"] is None

    closed = world.search()["closed"]
    assert [c["title"] for c in closed] == ["Senior Java Engineer 3"]
    assert world.jobs()["Senior Java Engineer 3"]["closed_at"]
    assert world.jobs()["Senior Java Engineer 1"]["missing_fetches"] == 0


def test_a_closed_posting_leaves_the_shortlist_and_cannot_be_applied_to(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    world.board.postings = [posting(1)]
    world.search(), world.search()
    gone = world.jobs()["Senior Java Engineer 2"]["id"]

    assert [j["title"] for j in world.tracker("jobs")] == ["Senior Java Engineer 1"]
    assert len(world.tracker("jobs", "--include-closed")) == 2
    assert "closed on" in world.tracker("decide-job", "--job-id", gone, "--decision", "shortlisted", ok=False)["error"]
    assert "closed on" in world.tracker("prepare-apply", "--job-id", gone, ok=False)["error"]


def test_a_partial_fetch_closes_nothing(world):
    world.board.postings = [posting(1), posting(2), posting(3)]
    world.search()
    world.board.postings, world.board.complete = [posting(1)], False
    for _ in range(3):
        summary = world.search()
        assert summary["closed"] == [] and summary["sources_incomplete"] == ["greenhouse:acme"]
    assert all(j["missing_fetches"] == 0 and j["closed_at"] is None for j in world.jobs().values())


def test_a_failed_fetch_closes_nothing(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    world.board.error = "HTTP Error 503"
    for _ in range(3):
        summary = world.search()
        assert summary["closed"] == [] and "503" in summary["errors"][0]
    assert all(j["closed_at"] is None and j["missing_fetches"] == 0 for j in world.jobs().values())
    con = importlib.import_module("db").connect()
    state = dict(con.execute("SELECT * FROM source_state WHERE board = 'greenhouse:acme'").fetchone())
    con.close()
    assert state["complete"] == 0 and "503" in state["error"] and state["last_complete_count"] == 2


def test_a_dry_run_changes_nothing(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    world.board.postings = [posting(1)]
    for _ in range(3):
        assert world.search("--dry-run")["closed"] == []
    assert world.jobs()["Senior Java Engineer 2"]["missing_fetches"] == 0


def test_a_board_that_suddenly_shrinks_is_reported_not_believed(world):
    world.board.postings = [posting(n) for n in range(1, 9)]
    world.search()
    world.board.postings = [posting(1), posting(2)]                        # 8 postings became 2
    for _ in range(2):
        summary = world.search()
        assert summary["closed"] == []
        assert summary["sources_suspect"] == [{"board": "greenhouse:acme", "was": 8, "now": 2,
                                               "note": "far fewer postings than last time; nothing was closed"}]
    assert all(j["missing_fetches"] == 0 for j in world.jobs().values())

    summary = world.search()                                               # the third time in a row it is accepted
    assert summary["sources_suspect"] == [] and summary["closed"] == []
    assert world.jobs()["Senior Java Engineer 5"]["missing_fetches"] == 1
    assert len(world.search()["closed"]) == 6


def test_a_closed_posting_that_comes_back_is_reopened(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    world.board.postings = [posting(1)]
    world.search(), world.search()
    assert world.jobs()["Senior Java Engineer 2"]["closed_at"]
    world.board.postings = [posting(1), posting(2)]
    summary = world.search()
    assert [r["title"] for r in summary["reopened"]] == ["Senior Java Engineer 2"] and summary["new_jobs"] == 0
    back = world.jobs()["Senior Java Engineer 2"]
    assert back["closed_at"] is None and back["missing_fetches"] == 0


def test_jobs_stored_before_boards_were_recorded_are_adopted(world):
    world.board.postings = [posting(1)]
    world.search()
    db = importlib.import_module("db")
    con = db.connect()
    with con:
        con.execute("UPDATE jobs SET board = NULL")
    con.close()
    world.board.postings = []
    world.search(), world.search()
    assert world.jobs()["Senior Java Engineer 1"]["closed_at"]


# ---------------------------------------------------------------- reposts and changes

def test_a_repost_is_linked_to_the_posting_it_replaces(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    job = world.jobs()["Senior Java Engineer 2"]["id"]
    world.tracker("apply", "--job-id", job, "--method", "manual", "--applied-at", "2026-12-02")
    world.board.postings = [posting(1)]
    world.search(), world.search()

    # the same role, same place, under a new address: the stored job is revived, not duplicated
    world.board.postings = [posting(1), posting(2, url="https://boards.greenhouse.io/acme/jobs/902")]
    summary = world.search()
    assert summary["new_jobs"] == 0 and summary["reposted"] == [
        {"job_id": job, "company": "Acme", "title": "Senior Java Engineer 2"}]
    revived = world.jobs()["Senior Java Engineer 2"]
    assert revived["closed_at"] is None and revived["url"].endswith("/902") and "reposted" in revived["match_notes"]
    assert len(world.jobs()) == 2

    # the same role in another city is a new job that points back at the closed one
    world.board.postings = [posting(1)]
    world.search(), world.search()
    world.board.postings = [posting(1), posting(2, url="https://boards.greenhouse.io/acme/jobs/903",
                                                 location="Munich, Germany")]
    summary = world.search()
    assert summary["new_jobs"] == 1 and summary["reposted"][0]["earlier_job_id"] == job
    new = [j for j in world.jobs().values() if j["url"].endswith("/903")]
    con = importlib.import_module("db").connect()
    row = con.execute("SELECT repost_of, match_notes FROM jobs WHERE url LIKE '%/903'").fetchone()
    con.close()
    assert row["repost_of"] == job and "you applied to that posting on 2026-12-02" in row["match_notes"]


def test_a_scored_job_whose_description_changes_must_be_read_again(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    jobs = world.jobs()
    scored, unscored = jobs["Senior Java Engineer 1"]["id"], jobs["Senior Java Engineer 2"]["id"]
    world.tracker("score-job", "--job-id", scored, "--score", "88")
    assert world.search()["changed_since_scored"] == []                    # same text: nothing to report

    changed = DESCRIPTION + " This role now requires on-site work five days a week and a security clearance."
    world.board.postings = [posting(1, description=changed), posting(2, description=changed)]
    summary = world.search()
    assert summary["changed_since_scored"] == [{"job_id": scored, "company": "Acme", "title": "Senior Java Engineer 1"}]
    jobs = world.jobs()
    assert jobs["Senior Java Engineer 1"]["changed_since_scored"] == 1
    assert jobs["Senior Java Engineer 2"]["changed_since_scored"] == 0     # never scored: nothing was relied on
    assert "security clearance" in jobs["Senior Java Engineer 2"]["description"]

    assert "changed after it was scored" in world.tracker("prepare-apply", "--job-id", scored, ok=False)["error"]
    world.tracker("score-job", "--job-id", scored, "--score", "60")
    assert world.tracker("prepare-apply", "--job-id", scored)["attempt_id"] == 1
    assert world.search()["changed_since_scored"] == []


def test_searching_twice_changes_nothing(world):
    world.board.postings = [posting(1), posting(2)]
    world.search()
    before = world.jobs()
    again = world.search()
    assert again["new_jobs"] == 0 and again["closed"] == [] and again["dropped"]["already_in_tracker"] == 2
    assert world.jobs() == before


# ---------------------------------------------------------------- salary

@pytest.mark.parametrize("text, expected", [
    ("USD 120000-150000 per year", (120000, 150000, "USD", "year")),
    ("$120k – $150k", (120000, 150000, "USD", None)),
    ("€70,000 - €90,000 per year", (70000, 90000, "EUR", "year")),
    ("70.000 - 85.000 EUR / year", (70000, 85000, "EUR", "year")),
    ("120-150k USD annually", (120000, 150000, "USD", "year")),
    ("£45 per hour", (45, 45, "GBP", "hour")),
    ("USD 5000-7000 per month", (5000, 7000, "USD", "month")),
    ("CHF 110'000", (110000, 110000, "CHF", None)),
    ("$90,000/yr", (90000, 90000, "USD", "year")),
    ("1.2M JPY monthly", (1200000, 1200000, "JPY", "month")),
])
def test_salary_text_is_read_into_numbers(data_dir, text, expected):
    salary = importlib.import_module("salary")
    got = salary.parse(text)
    assert (got["min"], got["max"], got["currency"], got["period"]) == expected


def test_salary_is_compared_only_when_it_can_be(data_dir):
    salary = importlib.import_module("salary")
    assert salary.parse("Competitive") is None and salary.parse(None) is None and salary.parse("") is None
    wanted = {"currency": "EUR", "period": "year", "expected": 85000}
    assert salary.below_expectation(salary.parse("EUR 60000-75000 per year"), wanted) is True
    assert salary.below_expectation(salary.parse("EUR 60000-90000 per year"), wanted) is False
    assert salary.below_expectation(salary.parse("EUR 5000-6000 per month"), wanted) is True     # 72,000 a year
    assert salary.below_expectation(salary.parse("EUR 7500 per month"), wanted) is False         # 90,000 a year
    assert salary.below_expectation(salary.parse("USD 60000-75000 per year"), wanted) is False   # another currency
    assert salary.below_expectation(salary.parse("EUR 60000-75000"), wanted) is False            # no period stated
    assert salary.below_expectation(salary.parse("EUR 60000 per year"), {"currency": "EUR", "expected": None}) is False
    assert salary.yearly(40, "hour") == 83200 and salary.yearly(40, None) is None


def test_the_search_stores_salary_numbers_and_notes_low_pay(world):
    world.board.postings = [posting(1, salary="EUR 60000-70000 per year"), posting(2, salary="EUR 90000-110000 per year"),
                            posting(3, salary="USD 50000 per year"), posting(4)]
    world.search()
    jobs = world.jobs()
    low = jobs["Senior Java Engineer 1"]
    assert (low["salary_min"], low["salary_max"], low["salary_currency"], low["salary_period"]) == (60000, 70000, "EUR", "year")
    assert "pay range is below your expectation" in low["match_notes"]
    for n in (2, 3, 4):
        assert "below your expectation" not in (jobs[f"Senior Java Engineer {n}"]["match_notes"] or "")
    assert jobs["Senior Java Engineer 4"]["salary_min"] is None


# ---------------------------------------------------------------- the newer sources

def keep_all(title, location, remote, region):
    return 0 if "sales" in title.lower() else 2


def test_workable(data_dir, monkeypatch):
    ats = importlib.import_module("sources.ats")
    feed = {"name": "Acme", "jobs": [
        {"title": "Backend Engineer", "url": "https://apply.workable.com/j/AAA", "telecommuting": True,
         "locations": [{"city": "Paris", "region": "IdF", "country": "France"}], "description": "<p>Java &amp; Kafka</p>",
         "published_on": "2026-12-01"},
        {"title": "Sales Lead", "url": "https://apply.workable.com/j/BBB", "telecommuting": False, "city": "Lyon",
         "country": "France", "description": "x", "published_on": "2026-12-02"}]}
    monkeypatch.setattr(ats, "fetch_json", lambda url, **k: feed)
    found = ats.workable("acme", "", keep_all)
    assert len(found) == 1 and found.complete and found.total == 2
    assert found.live == {"https://apply.workable.com/j/AAA", "https://apply.workable.com/j/BBB"}
    job = found[0]
    assert (job["company"], job["location"], job["remote"], job["region"]) == ("Acme", "Paris, IdF, France", True, "Paris, IdF, France")
    assert job["description"] == "Java & Kafka" and job["posted"] == "2026-12-01" and job["source"] == "workable"


def test_recruitee(data_dir, monkeypatch):
    ats = importlib.import_module("sources.ats")
    feed = {"offers": [
        {"title": "Java Developer", "status": "published", "careers_url": "https://acme.recruitee.com/o/java",
         "locations": [{"city": "Amsterdam", "country": "Netherlands"}], "remote": False, "description": "<p>Spring</p>",
         "requirements": "<ul><li>Kafka</li></ul>", "published_at": "2026-12-09 10:27:30 UTC",
         "salary": {"min": 60000, "max": 80000, "currency": "EUR", "period": "year"}, "company_name": "Acme BV"},
        {"title": "Old role", "status": "archived", "careers_url": "https://acme.recruitee.com/o/old", "locations": []}]}
    monkeypatch.setattr(ats, "fetch_json", lambda url, **k: feed)
    found = ats.recruitee("acme", "", keep_all)
    assert len(found) == 1 and found.live == {"https://acme.recruitee.com/o/java"}
    job = found[0]
    assert job["company"] == "Acme BV" and job["location"] == "Amsterdam, Netherlands" and job["posted"] == "2026-12-09"
    assert "Spring" in job["description"] and "Kafka" in job["description"]
    assert job["salary"] == "EUR 60000-80000 per year"


def test_smartrecruiters_pages_details_and_completeness(data_dir, monkeypatch):
    ats = importlib.import_module("sources.ats")
    monkeypatch.setattr(ats, "SMARTRECRUITERS_PAGE", 2)
    rows = [{"id": str(n), "name": f"Backend Engineer {n}" if n != 3 else "Sales Rep", "releasedDate": f"2026-12-0{n}",
             "location": {"fullLocation": "Berlin, Germany", "remote": False}, "company": {"name": "Acme"}}
            for n in range(1, 6)]
    asked = []

    def fake(url, **k):
        asked.append(url)
        if "/postings?" in url:
            offset = int(url.split("offset=")[1])
            return {"totalFound": 5, "content": rows[offset:offset + 2]}
        if url.endswith("/4"):
            raise RuntimeError("detail request failed")
        return {"jobAd": {"sections": {"jobDescription": {"text": "<p>Java</p>"}, "qualifications": {"text": "Kafka"}}}}

    monkeypatch.setattr(ats, "fetch_json", fake)
    found = ats.smartrecruiters("Acme", "", keep_all)
    assert len([u for u in asked if "/postings?" in u]) == 3 and found.total == 5
    assert sorted(j["url"] for j in found) == [f"https://jobs.smartrecruiters.com/Acme/{n}" for n in (1, 2, 4, 5)]
    assert found.complete is False                                          # one description could not be read
    assert next(j for j in found if j["url"].endswith("/1"))["description"] == "Java\nKafka"

    monkeypatch.setattr(ats, "SMARTRECRUITERS_MAX_PAGES", 2)                # the board is longer than the limit
    assert ats.smartrecruiters("Acme", "", lambda *a: 0).complete is False
    monkeypatch.setattr(ats, "SMARTRECRUITERS_MAX_PAGES", 5)
    assert ats.smartrecruiters("Acme", "", lambda *a: 0).complete is True


def test_greenhouse_reports_a_failed_detail_request(data_dir, monkeypatch):
    ats = importlib.import_module("sources.ats")

    def fake(url, **k):
        if url.endswith("/jobs"):
            return {"jobs": [{"id": n, "title": "Backend Engineer", "absolute_url": f"https://boards.greenhouse.io/a/jobs/{n}",
                              "location": {"name": "Berlin"}} for n in (1, 2)]}
        if url.endswith("/2"):
            raise RuntimeError("timeout")
        return {"content": "<p>Java</p>"}

    monkeypatch.setattr(ats, "fetch_json", fake)
    found = ats.greenhouse("a", "A", keep_all)
    assert len(found) == 2 and found.complete is False and found.total == 2


def test_job_boards_say_when_they_were_read_only_in_part(data_dir, monkeypatch):
    boards = importlib.import_module("sources.boards")
    row = {"company_name": "A", "title": "T", "location": "Berlin", "url": "https://x.example/1", "remote": False}
    monkeypatch.setattr(boards, "fetch_json", lambda url, **k: {"data": [row]})
    assert boards.arbeitnow(pages=2).complete is False                     # stopped at the page limit
    pages = iter([{"data": [row]}, {"data": []}])
    monkeypatch.setattr(boards, "fetch_json", lambda url, **k: next(pages))
    assert boards.arbeitnow(pages=3).complete is True                      # reached the end of the board
    monkeypatch.setattr(boards, "fetch_json", lambda url, **k: {"jobs": []})
    assert boards.remotive().complete is True and boards.jobicy().complete is True


# ---------------------------------------------------------------- adding a company

@pytest.mark.parametrize("url, expected", [
    ("https://boards.greenhouse.io/acme", ("greenhouse", "acme")),
    ("https://job-boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
    ("https://boards.greenhouse.io/embed/job_board?for=acme&b=1", ("greenhouse", "acme")),
    ("jobs.lever.co/acme-labs/abc-123", ("lever", "acme-labs")),
    ("https://jobs.ashbyhq.com/Acme/6f2b", ("ashby", "Acme")),
    ("https://apply.workable.com/acme/j/ABC/", ("workable", "acme")),
    ("https://acme.workable.com/", ("workable", "acme")),
    ("https://jobs.smartrecruiters.com/AcmeGroup/7440", ("smartrecruiters", "AcmeGroup")),
    ("https://careers.smartrecruiters.com/AcmeGroup", ("smartrecruiters", "AcmeGroup")),
    ("https://acme.recruitee.com/o/java-developer", ("recruitee", "acme")),
])
def test_the_platform_and_board_are_read_from_the_address(data_dir, url, expected):
    companies = importlib.import_module("companies")
    assert companies.detect(url) == expected


def test_add_company_checks_the_feed_and_the_next_search_reads_it(world, monkeypatch):
    companies = importlib.import_module("companies")
    asked = []

    def lever(token, name, keep):
        from sources.common import Postings
        asked.append(token)
        if token == "ghost":
            raise RuntimeError("HTTP Error 404: Not Found")
        return Postings([], live={"https://jobs.lever.co/globex/1", "https://jobs.lever.co/globex/2"})

    monkeypatch.setitem(companies.ATS, "lever", lever)
    code, out = run_cli("companies", "add", "https://jobs.lever.co/globex", "--name", "Globex")
    assert code == 0 and out["added"] is True and out["open_postings"] == 2, out
    assert (out["platform"], out["board"], out["name"]) == ("lever", "globex", "Globex")
    local = json.loads((world.folder / "companies.local.json").read_text(encoding="utf-8"))
    assert local["lever"] == {"globex": "Globex"}
    assert json.loads((world.folder / "companies.json").read_text(encoding="utf-8")) == {"greenhouse": {"acme": "Acme"}}

    code, out = run_cli("companies", "add", "https://jobs.lever.co/globex")
    assert code == 0 and out["added"] is False and "already" in out["note"]
    code, out = run_cli("companies", "add", "https://jobs.lever.co/ghost")
    assert code == 1 and "did not answer" in out["error"]
    code, out = run_cli("companies", "add", "https://boards.greenhouse.io/acme")
    assert out["added"] is False                                           # in the shipped list already

    # the next search asks the new board for its postings
    seen = []
    search = importlib.import_module("search")
    search.BOARDS = {}
    search.ATS = {"lever": lambda token, display, keep: seen.append((token, display)) or [],
                  "greenhouse": world.board.fetch}
    search.ThreadPoolExecutor = helpers._SyncPool
    search.as_completed = lambda tasks: list(tasks)
    code, summary = run_cli("search")
    assert code == 0 and seen == [("globex", "Globex")] and world.board.calls == ["acme"]

    code, out = run_cli("companies", "list")
    rows = {(r["platform"], r["board"]): r for r in out["companies"]}
    assert rows[("lever", "globex")]["yours"] is True and rows[("greenhouse", "acme")]["yours"] is False
    assert rows[("greenhouse", "acme")]["complete"] is True and rows[("greenhouse", "acme")]["postings"] == 0

    assert run_cli("companies", "remove", "greenhouse", "acme")[0] == 1    # only your own can be removed
    assert run_cli("companies", "remove", "lever", "globex")[1]["removed"] is True
    assert "globex" not in search.load_companies().get("lever", {})


def test_a_careers_page_is_read_when_its_address_names_no_platform(world, monkeypatch):
    companies = importlib.import_module("companies")
    page = '<html><a href="https://jobs.ashbyhq.com/initech/abc">Open roles</a></html>'
    monkeypatch.setattr(companies, "fetch_page", lambda url: page)
    assert companies.detect("https://www.initech.example/careers") == ("ashby", "initech")

    monkeypatch.setattr(companies, "fetch_page", lambda url: "<html>no jobs here</html>")
    with pytest.raises(companies.CompanyError, match="No supported hiring platform"):
        companies.detect("https://www.initech.example/careers")
    with pytest.raises(companies.CompanyError, match="Workday"):
        companies.detect("https://initech.wd5.myworkdayjobs.com/External")
    monkeypatch.setattr(companies, "fetch_page", lambda url: (_ for _ in ()).throw(OSError("refused")))
    with pytest.raises(companies.CompanyError, match="Could not open"):
        companies.detect("https://www.initech.example/careers")
    with pytest.raises(companies.CompanyError, match="web address"):
        companies.detect("file:///etc/passwd")
