"""Company job boards on Greenhouse, Lever, Ashby, Workable, SmartRecruiters and Recruitee.

Public JSON feeds, no keys needed. Each fetcher takes a `keep(title, location, remote, region)`
callback so that descriptions are only downloaded or kept for postings that pass the cheap
title and location filters. It returns 2 for a wanted title, 1 for a title no list matched
(worth a look at the description), 0 to drop.

Each returns a Postings list: the postings kept, whether the fetch was complete, and the URL
of every posting on the board (kept or not), which is how a closed posting is noticed.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .common import Postings, fetch_json, job, salary_text, strip_html

GREENHOUSE_REVIEW_LIMIT = 20
SMARTRECRUITERS_PAGE = 100
SMARTRECRUITERS_MAX_PAGES = 15      # 1,500 postings; a larger board is read in part and reported incomplete
SMARTRECRUITERS_DETAIL_LIMIT = 60   # descriptions cost one request each


def greenhouse(token: str, name: str, keep) -> Postings:
    listing = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    wanted, maybe, live = [], [], set()
    for j in listing.get("jobs", []):
        live.add((j.get("absolute_url") or "").strip())
        location = (j.get("location") or {}).get("name") or ""
        verdict = keep(j.get("title") or "", location, False, "")
        if verdict:
            (wanted if verdict == 2 else maybe).append((j, location))
    # A description costs one request here, so only the newest few unmatched titles are looked at.
    maybe.sort(key=lambda item: item[0].get("first_published") or item[0].get("updated_at") or "", reverse=True)
    wanted += maybe[:GREENHOUSE_REVIEW_LIMIT]
    failed = []

    def detail(item):
        j, location = item
        description = ""
        try:  # the list feed has no description; fetch it only for postings that passed the filter
            d = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{j['id']}", retries=1)
            description = strip_html(d.get("content"))
        except Exception:
            failed.append(j.get("id"))
        return job(company=name or j.get("company_name"), title=j.get("title"), location=location,
                   url=j.get("absolute_url"), source="greenhouse", description=description,
                   posted=j.get("first_published") or j.get("updated_at"))

    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(detail, wanted))
    return Postings(found, complete=not failed, live=live)


def lever(token: str, name: str, keep) -> Postings:
    out, live = [], set()
    for j in fetch_json(f"https://api.lever.co/v0/postings/{token}?mode=json"):
        live.add((j.get("hostedUrl") or "").strip())
        cats = j.get("categories") or {}
        places = cats.get("allLocations") or [cats.get("location") or ""]
        location = "; ".join(p for p in places if p)
        remote = (j.get("workplaceType") or "").lower() == "remote"
        if not keep(j.get("text") or "", location, remote, location if remote else ""):
            continue
        body = "\n".join(x for x in (j.get("descriptionPlain"), j.get("additionalPlain")) if x)
        for block in j.get("lists") or []:
            body += f"\n{block.get('text', '')}\n{strip_html(block.get('content'))}"
        out.append(job(company=name, title=j.get("text"), location=location, remote=remote,
                       region=location if remote else "", url=j.get("hostedUrl"), source="lever",
                       description=body.strip()[:8000], posted=j.get("createdAt")))
    return Postings(out, live=live)


def ashby(token: str, name: str, keep) -> Postings:
    data = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true")
    out, live = [], set()
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        url = j.get("jobUrl") or j.get("applyUrl")
        live.add((url or "").strip())
        places = [j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        location = "; ".join(p for p in places if p)
        remote = bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote"
        if not keep(j.get("title") or "", location, remote, location if remote else ""):
            continue
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        out.append(job(company=name, title=j.get("title"), location=location, remote=remote,
                       region=location if remote else "", url=url,
                       source="ashby", description=(j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")))[:8000],
                       posted=j.get("publishedAt"), salary=comp or None))
    return Postings(out, live=live)


def workable(token: str, name: str, keep) -> Postings:
    data = fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{quote(token)}?details=true")
    out, live = [], set()
    for j in data.get("jobs", []):
        url = j.get("url") or j.get("shortlink")
        live.add((url or "").strip())
        places = []
        for place in j.get("locations") or [j]:
            parts = [place.get("city"), place.get("region") or place.get("state"), place.get("country")]
            places.append(", ".join(p for p in parts if p))
        location = "; ".join(dict.fromkeys(p for p in places if p))
        remote = bool(j.get("telecommuting"))
        if not keep(j.get("title") or "", location, remote, location if remote else ""):
            continue
        out.append(job(company=name or data.get("name"), title=j.get("title"), location=location, remote=remote,
                       region=location if remote else "", url=url, source="workable",
                       description=strip_html(j.get("description")), posted=j.get("published_on") or j.get("created_at")))
    return Postings(out, live=live)


def recruitee(token: str, name: str, keep) -> Postings:
    data = fetch_json(f"https://{quote(token)}.recruitee.com/api/offers/")
    out, live = [], set()
    for j in data.get("offers", []):
        if (j.get("status") or "published") != "published":
            continue
        url = j.get("careers_url") or j.get("careers_apply_url")
        live.add((url or "").strip())
        places = [", ".join(p for p in (place.get("city") or place.get("name"), place.get("country")) if p)
                  for place in j.get("locations") or []]
        location = "; ".join(dict.fromkeys(p for p in places if p)) or j.get("location") or ""
        remote = bool(j.get("remote"))
        if not keep(j.get("title") or "", location, remote, location if remote else ""):
            continue
        pay = j.get("salary") or {}
        out.append(job(company=name or j.get("company_name"), title=j.get("title"), location=location, remote=remote,
                       region=location if remote else "", url=url, source="recruitee",
                       description=strip_html(f"{j.get('description') or ''}\n{j.get('requirements') or ''}"),
                       posted=j.get("published_at") or j.get("created_at"),
                       salary=salary_text(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("period"))))
    return Postings(out, live=live)


def smartrecruiters(token: str, name: str, keep) -> Postings:
    base = f"https://api.smartrecruiters.com/v1/companies/{quote(token)}/postings"
    rows, total, complete = [], None, True
    for page in range(SMARTRECRUITERS_MAX_PAGES):
        data = fetch_json(f"{base}?limit={SMARTRECRUITERS_PAGE}&offset={page * SMARTRECRUITERS_PAGE}")
        total = data.get("totalFound", total)
        rows += data.get("content", [])
        if not data.get("content") or (total is not None and len(rows) >= total):
            break
    else:
        complete = False                   # the page limit was reached before the end of the board

    def link(j):
        return f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}"

    wanted, maybe, live = [], [], set()
    for j in rows:
        live.add(link(j))
        place = j.get("location") or {}
        location = place.get("fullLocation") or ", ".join(p for p in (place.get("city"), place.get("country")) if p)
        remote = bool(place.get("remote"))
        verdict = keep(j.get("name") or "", location, remote, location if remote else "")
        if verdict:
            (wanted if verdict == 2 else maybe).append((j, location, remote))
    maybe.sort(key=lambda item: item[0].get("releasedDate") or "", reverse=True)
    wanted += maybe[:GREENHOUSE_REVIEW_LIMIT]
    if len(wanted) > SMARTRECRUITERS_DETAIL_LIMIT:
        wanted.sort(key=lambda item: item[0].get("releasedDate") or "", reverse=True)
        wanted, complete = wanted[:SMARTRECRUITERS_DETAIL_LIMIT], False
    failed = []

    def detail(item):
        j, location, remote = item
        description = ""
        try:
            d = fetch_json(f"{base}/{j['id']}", retries=1)
            sections = ((d.get("jobAd") or {}).get("sections") or {})
            description = strip_html("\n".join((sections.get(k) or {}).get("text") or "" for k in
                                               ("jobDescription", "qualifications", "additionalInformation")))
        except Exception:
            failed.append(j.get("id"))
        return job(company=name or (j.get("company") or {}).get("name"), title=j.get("name"), location=location,
                   remote=remote, region=location if remote else "", url=link(j), source="smartrecruiters",
                   description=description, posted=j.get("releasedDate"))

    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(detail, wanted))
    return Postings(found, complete=complete and not failed, live=live)


ATS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby,
       "workable": workable, "smartrecruiters": smartrecruiters, "recruitee": recruitee}
