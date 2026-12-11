"""Free remote-job boards with public JSON APIs. No keys needed.

Each returns a Postings list. A board read only as far as a page limit reports complete=False:
it shows the newest postings, not everything on the board.
"""
from __future__ import annotations

from urllib.parse import quote

from .common import Postings, fetch_json, job, salary_text, strip_html


def remotive() -> list[dict]:
    data = fetch_json("https://remotive.com/api/remote-jobs")
    return Postings(job(company=j.get("company_name"), title=j.get("title"), location="Remote", remote=True,
                region=j.get("candidate_required_location") or "", url=j.get("url"), source="remotive",
                description=strip_html(j.get("description")), posted=j.get("publication_date"),
                salary=j.get("salary") or None)
            for j in data.get("jobs", []))


def remoteok() -> list[dict]:
    data = fetch_json("https://remoteok.com/api")
    out = []
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue  # first element is a legal notice
        out.append(job(company=j.get("company"), title=j.get("position"), location="Remote", remote=True,
                       region=j.get("location") or "", url=j.get("url") or j.get("apply_url"),
                       source="remoteok", description=strip_html(j.get("description")), posted=j.get("date"),
                       salary=salary_text(j.get("salary_min"), j.get("salary_max"), "USD", "year")))
    return Postings(out, complete=False)          # the feed carries only the newest postings


def arbeitnow(pages: int = 3) -> list[dict]:
    out = []
    for page in range(1, pages + 1):
        data = fetch_json(f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        rows = data.get("data", [])
        if not rows:
            break
        for j in rows:
            # A Europe-focused board: remote roles here are assumed Europe-only unless the location says otherwise.
            out.append(job(company=j.get("company_name"), title=j.get("title"), location=j.get("location"),
                           remote=bool(j.get("remote")), region="Europe",
                           url=j.get("url"), source="arbeitnow", description=strip_html(j.get("description")),
                           posted=j.get("created_at")))
    else:
        return Postings(out, complete=False)      # stopped at the page limit, not at the end
    return Postings(out)


def himalayas(pages: int = 10, page_size: int = 20) -> list[dict]:
    out = []
    for page in range(pages):
        data = fetch_json(f"https://himalayas.app/jobs/api?limit={page_size}&offset={page * page_size}")
        rows = data.get("jobs", [])
        if not rows:
            break
        for j in rows:
            restrictions = j.get("locationRestrictions") or []
            names = [r if isinstance(r, str) else (r.get("name") or "") for r in restrictions]
            out.append(job(company=j.get("companyName"), title=j.get("title"), location="Remote", remote=True,
                           region=", ".join(n for n in names if n) or "Worldwide",
                           url=j.get("applicationLink") or j.get("guid"), source="himalayas",
                           description=strip_html(j.get("description") or j.get("excerpt")),
                           posted=j.get("pubDate"),
                           salary=salary_text(j.get("minSalary"), j.get("maxSalary"), j.get("currency"),
                                              j.get("salaryPeriod"))))
        if len(rows) < page_size:
            break
    else:
        return Postings(out, complete=False)
    return Postings(out)


def jobicy(tags: tuple[str, ...] = ()) -> list[dict]:
    """Tags come from source_tags.jobicy in the search profile; with none, the newest jobs of any kind."""
    out, seen, complete = [], set(), True
    for tag in tags or ("",):
        try:
            data = fetch_json("https://jobicy.com/api/v2/remote-jobs?count=50" + (f"&tag={quote(tag)}" if tag else ""))
        except Exception:
            complete = False
            continue  # an unknown tag returns an error; the others still count
        complete = complete and len(data.get("jobs", [])) < 50      # 50 is the most the feed returns
        for j in data.get("jobs", []):
            if j.get("id") in seen:
                continue
            seen.add(j.get("id"))
            out.append(job(company=j.get("companyName"), title=j.get("jobTitle"), location="Remote", remote=True,
                           region=j.get("jobGeo") or "", url=j.get("url"), source="jobicy",
                           description=strip_html(j.get("jobDescription") or j.get("jobExcerpt")),
                           posted=j.get("pubDate"),
                           salary=salary_text(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"),
                                              j.get("salaryPeriod"))))
    return Postings(out, complete=complete)


BOARDS = {
    "remotive": remotive,
    "remoteok": remoteok,
    "arbeitnow": arbeitnow,
    "himalayas": himalayas,
    "jobicy": jobicy,
}
