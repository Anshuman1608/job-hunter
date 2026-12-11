"""Company job boards hosted on Greenhouse, Lever and Ashby. Public JSON feeds, no keys needed.

Each fetcher takes a `keep(title, location, remote, region)` callback so that descriptions are
only downloaded or kept for postings that pass the cheap title and location filters. It returns
2 for a wanted title, 1 for a title no list matched (worth a look at the description), 0 to drop.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from .common import fetch_json, job, strip_html

GREENHOUSE_REVIEW_LIMIT = 20


def greenhouse(token: str, name: str, keep) -> list[dict]:
    listing = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    wanted, maybe = [], []
    for j in listing.get("jobs", []):
        location = (j.get("location") or {}).get("name") or ""
        verdict = keep(j.get("title") or "", location, False, "")
        if verdict:
            (wanted if verdict == 2 else maybe).append((j, location))
    # A description costs one request here, so only the newest few unmatched titles are looked at.
    maybe.sort(key=lambda item: item[0].get("first_published") or item[0].get("updated_at") or "", reverse=True)
    wanted += maybe[:GREENHOUSE_REVIEW_LIMIT]

    def detail(item):
        j, location = item
        description = ""
        try:  # the list feed has no description; fetch it only for postings that passed the filter
            d = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{j['id']}", retries=1)
            description = strip_html(d.get("content"))
        except Exception:
            pass
        return job(company=name or j.get("company_name"), title=j.get("title"), location=location,
                   url=j.get("absolute_url"), source="greenhouse", description=description,
                   posted=j.get("first_published") or j.get("updated_at"))

    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(detail, wanted))


def lever(token: str, name: str, keep) -> list[dict]:
    out = []
    for j in fetch_json(f"https://api.lever.co/v0/postings/{token}?mode=json"):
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
    return out


def ashby(token: str, name: str, keep) -> list[dict]:
    data = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        places = [j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        location = "; ".join(p for p in places if p)
        remote = bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote"
        if not keep(j.get("title") or "", location, remote, location if remote else ""):
            continue
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        out.append(job(company=name, title=j.get("title"), location=location, remote=remote,
                       region=location if remote else "", url=j.get("jobUrl") or j.get("applyUrl"),
                       source="ashby", description=(j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")))[:8000],
                       posted=j.get("publishedAt"), salary=comp or None))
    return out


ATS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}
