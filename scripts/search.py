"""Find new jobs: fetch from every source, filter, dedupe, pre-score, store in the tracker.

    uv run python scripts/search.py                 # all sources
    uv run python scripts/search.py --sources remotive,greenhouse
    uv run python scripts/search.py --dry-run       # show what would be added, store nothing

Prints a JSON summary. New jobs land in the tracker with decision 'new' and a pre_score;
Claude then reads the best ones (tracker.py job --job-id N) and gives the real match score.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import db
from matching import LocationMatcher, PreScorer, TitleFilter
from sources.ats import ATS
from sources.boards import BOARDS

CONFIG = db.ROOT / "config"


def load(name: str) -> dict:
    path = CONFIG / name
    if not path.exists():
        sys.exit(f"Missing config/{name}. Copy config/{name.replace('.json', '.example.json')} and fill it in.")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Search job sources and store new matches")
    ap.add_argument("--sources", default="all",
                    help="comma list of: " + ", ".join([*BOARDS, *ATS]) + " (default all)")
    ap.add_argument("--top", type=int, default=25, help="how many new jobs to list in the summary")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    prefs, profile, companies = load("preferences.json"), load("profile.json"), load("companies.json")
    titles, places, scorer = TitleFilter(prefs), LocationMatcher(prefs), PreScorer(profile, prefs)
    min_pre = prefs.get("min_pre_score", 45)
    max_age = prefs.get("max_posting_age_days", 21)
    blocklist = [b.lower() for b in prefs.get("company_blocklist", [])]
    wanted = set(BOARDS) | set(ATS) if args.sources == "all" else {s.strip() for s in args.sources.split(",")}
    unknown = wanted - set(BOARDS) - set(ATS)
    if unknown:
        sys.exit(f"Unknown source(s): {', '.join(sorted(unknown))}")

    def keep(title, location, remote, region) -> bool:
        return titles.level(title) > 0 and places.classify(location, remote, region) is not None

    # ---- fetch everything concurrently; one failing source never stops the run
    tasks = {}
    with ThreadPoolExecutor(10) as pool:
        for name, fn in BOARDS.items():
            if name in wanted:
                tasks[pool.submit(fn)] = (name, name)
        for kind, fn in ATS.items():
            if kind in wanted:
                for token, display in companies.get(kind, {}).items():
                    tasks[pool.submit(fn, token, display, keep)] = (kind, f"{kind}:{token}")
        fetched: dict[str, int] = {}
        errors: list[str] = []
        raw: list[dict] = []
        for fut in as_completed(tasks):
            source, label = tasks[fut]
            try:
                jobs = fut.result()
            except Exception as e:
                errors.append(f"{label}: {type(e).__name__}: {e}")
                continue
            fetched[source] = fetched.get(source, 0) + len(jobs)
            raw.extend(jobs)

    # ---- filter and pre-score
    today = dt.date.today()
    drops = {"title": 0, "location": 0, "blocklist": 0, "too_old": 0, "experience": 0, "low_score": 0,
             "duplicate_in_run": 0, "already_in_tracker": 0}
    seen: set[str] = set()
    candidates = []
    for j in raw:
        if not j["company"] or not j["title"] or not j["url"]:
            continue
        level = titles.level(j["title"])
        if not level:
            drops["title"] += 1; continue
        place = places.classify(j["location"], j["remote"], j["region"])
        if not place:
            drops["location"] += 1; continue
        if any(b in j["company"].lower() for b in blocklist):
            drops["blocklist"] += 1; continue
        if j["source"] in BOARDS and j["posted"]:  # company boards list only live openings
            if (today - dt.date.fromisoformat(j["posted"])).days > max_age:
                drops["too_old"] += 1; continue
        scored = scorer.score(j["title"], j["description"], level, place)
        if scored is None:
            drops["experience"] += 1; continue
        if scored["score"] < min_pre:
            drops["low_score"] += 1; continue
        where = j["location"]
        if j["remote"] and j["region"] and j["region"].lower() not in where.lower():
            where = f"{where} ({j['region']})"
        key = db.dedupe_key(j["company"], j["title"], where)
        # The same role is often posted once per spelling of a city; keep one per location tier.
        run_key = db.dedupe_key(j["company"], j["title"], place["label"])
        if run_key in seen:
            drops["duplicate_in_run"] += 1; continue
        seen.add(run_key)
        candidates.append({**j, "location": where[:200], "key": key, "pre_score": scored["score"],
                           "tier": place["priority"], "tier_label": place["label"], "notes": scored["notes"]})

    # ---- store what is new
    con = db.connect()
    added = []
    try:
        with con:
            for c in sorted(candidates, key=lambda c: (-c["pre_score"], c["tier"])):
                if con.execute("SELECT 1 FROM jobs WHERE dedupe_key = ? OR url = ?", (c["key"], c["url"])).fetchone():
                    drops["already_in_tracker"] += 1
                    continue
                job_id = None
                if not args.dry_run:
                    job_id = con.execute(
                        "INSERT INTO jobs (company, title, location, remote, url, source, description, posted_date, "
                        "salary, match_notes, decision, dedupe_key, first_seen, pre_score, location_tier) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,'new',?,?,?,?)",
                        (c["company"], c["title"], c["location"], int(c["remote"]), c["url"], c["source"],
                         c["description"], c["posted"], c["salary"], c["notes"] or None, c["key"], db.now(),
                         c["pre_score"], c["tier"])).lastrowid
                added.append({"job_id": job_id, "pre_score": c["pre_score"], "company": c["company"],
                              "title": c["title"], "location": c["location"], "tier": c["tier_label"],
                              "source": c["source"], "notes": c["notes"], "url": c["url"]})
    finally:
        con.close()

    by_tier: dict[str, int] = {}
    for a in added:
        by_tier[a["tier"]] = by_tier.get(a["tier"], 0) + 1
    summary = {
        "dry_run": args.dry_run,
        "fetched_by_source": dict(sorted(fetched.items())),
        "fetched_total": len(raw),
        "dropped": drops,
        "new_jobs": len(added),
        "new_by_location": by_tier,
        "errors": errors,
        "top": added[:args.top],
    }
    logs = db.DATA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"search-{dt.datetime.now():%Y%m%d-%H%M%S}.json").write_text(
        json.dumps({**summary, "top": added}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
