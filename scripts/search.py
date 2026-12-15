"""Find new jobs: fetch from every source, filter, dedupe, pre-score, store in the tracker.

    uv run python scripts/search.py                 # all sources
    uv run python scripts/search.py --sources remotive,greenhouse
    uv run python scripts/search.py --dry-run       # show what would be added, store nothing
    uv run python scripts/search.py --why "acme"    # why a company or title did not show up

Prints a JSON summary. New jobs land in the tracker with decision 'new' and a pre_score;
Claude then reads the best ones (tracker.py job --job-id N) and gives the real match score.
Jobs whose title matched no list but whose description fits are stored as 'review'.

Every posting that is discarded is written, with the reason, to data/logs/search-<time>.jsonl.

Each run also records how complete every fetch was, marks stored jobs closed when their
company board no longer lists them (see hygiene.py), links a repost to the posting it
replaces, and flags a scored job whose description has changed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import config
import db
import hygiene
import salary
from matching import Blocklist, LocationMatcher, PreScorer, TitleFilter
from sources.ats import ATS
from sources.boards import BOARDS
from sources.sites import SITES

WISHLIST_BONUS = 5       # pre-score points for a company on company_wishlist
REVIEW_CAP = 15          # most 'review' jobs stored per run
LOG_DAYS = 30            # search logs older than this are deleted


def profile_hash(search: dict) -> str:
    return hashlib.sha256(json.dumps(search, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def prune_logs(folder) -> None:
    cutoff = time.time() - LOG_DAYS * 86400
    for f in folder.glob("search-*.json*"):
        if f.stat().st_mtime < cutoff:
            f.unlink()


def why(text: str) -> dict:
    """What happened to postings whose company or title contains `text`: stored, or dropped and why."""
    needle = text.lower()
    con = db.connect()
    try:
        stored = [dict(r) for r in con.execute(
            "SELECT id AS job_id, company, title, location, decision, skip_reason, pre_score, match_score, "
            "eligibility, campaign, first_seen FROM jobs WHERE lower(company) LIKE ? OR lower(title) LIKE ? "
            "ORDER BY first_seen DESC LIMIT 50", (f"%{needle}%", f"%{needle}%"))]
    finally:
        con.close()
    dropped: dict[tuple, dict] = {}
    logs = sorted((db.DATA / "logs").glob("search-*.jsonl"), reverse=True) if (db.DATA / "logs").exists() else []
    for log in logs:                                   # newest first, so the latest decision wins
        for line in log.read_text(encoding="utf-8").splitlines()[1:]:
            row = json.loads(line)
            if needle in row["company"].lower() or needle in row["title"].lower():
                key = (row["company"], row["title"], row["location"])
                dropped.setdefault(key, {**row, "log": log.name})
    return {"query": text, "stored": stored, "dropped": list(dropped.values())[:50],
            "dropped_total": len(dropped), "logs_searched": len(logs),
            "note": f"Dropped postings come from the last {LOG_DAYS} days of search logs."}


class Screen:
    """The cheap filters and the pre-score. Shared by the search and the setup preview."""

    def __init__(self, cfg: config.Config):
        prefs, search = cfg.prefs, cfg.search
        self.titles, self.places = TitleFilter(search), LocationMatcher(prefs)
        self.scorer = PreScorer(search, cfg.profile.get("experience_years", 0))
        self.blocklist = Blocklist(prefs["company_blocklist"])
        self.wishlist = Blocklist(prefs["company_wishlist"])        # same name matching, opposite meaning
        self.min_pre = search["min_pre_score"]
        self.review_min = search["review_min_weight"]
        self.max_age = prefs["max_posting_age_days"]
        self.pay = prefs.get("salary") or {}
        self.log: list[dict] = []     # one record per discarded posting

    def discard(self, j: dict, stage: str, reason: str, term: str = "") -> None:
        self.log.append({"company": j.get("company", ""), "title": j.get("title", ""),
                         "location": j.get("location", ""), "source": j.get("source", ""), "url": j.get("url", ""),
                         "stage": stage, "reason": reason, "term": term})

    def keep_for(self, kind: str, company: str, titles_too: bool = True):
        """The cheap check a company board runs before fetching or keeping a posting.

        Returns 2 for a wanted title, 1 for an unmatched title worth a look at its description,
        0 to drop. Drops are logged here because the posting never reaches run().
        With titles_too=False only the location is checked (the preview decides titles later).
        """
        def keep(title, location, remote, region) -> int:
            posting = {"company": company, "title": title, "location": location, "source": kind}
            level, reason, term = self.titles.explain(title)
            if titles_too and not level and (reason == "excluded" or self.review_min is None):
                self.discard(posting, "title", "TITLE_EXCLUDED" if reason == "excluded" else "TITLE_UNMATCHED", term)
                return 0
            if self.places.classify(location, remote, region) is None:
                self.discard(posting, "location", "LOCATION_INELIGIBLE")
                return 0
            return 2 if level else 1
        return keep

    def run(self, raw: list[dict], today: dt.date) -> tuple[list[dict], dict]:
        """Filter, pre-score and dedupe. Returns (candidates to store, count per drop reason)."""
        discard = self.discard
        drops = {"title": 0, "location": 0, "blocklist": 0, "too_old": 0, "experience": 0, "low_score": 0,
                 "duplicate_in_run": 0, "already_in_tracker": 0}
        seen: set[str] = set()
        candidates = []
        for j in raw:
            if not j["company"] or not j["title"] or not j["url"]:
                continue
            level, reason, term = self.titles.explain(j["title"])
            for_review = False
            if not level:
                if reason == "excluded" or self.review_min is None:
                    drops["title"] += 1
                    discard(j, "title", "TITLE_EXCLUDED" if reason == "excluded" else "TITLE_UNMATCHED", term)
                    continue
                for_review = True              # no list matched the title; the description decides below
            place = self.places.classify(j["location"], j["remote"], j["region"])
            if not place:
                drops["location"] += 1; discard(j, "location", "LOCATION_INELIGIBLE"); continue
            if self.blocklist.blocks(j["company"]):
                drops["blocklist"] += 1; discard(j, "blocklist", "COMPANY_BLOCKLISTED"); continue
            if (j["source"] in BOARDS or j["source"] in SITES) and j["posted"]:  # company boards list only live openings
                if (today - dt.date.fromisoformat(j["posted"])).days > self.max_age:
                    drops["too_old"] += 1; discard(j, "age", "POSTING_TOO_OLD", j["posted"]); continue
            scored = self.scorer.score(j["title"], j["description"], level, place)
            if scored is None:
                drops["experience"] += 1; discard(j, "pre-score", "EXPERIENCE_GAP"); continue
            if self.wishlist.blocks(j["company"]):
                scored["score"] = min(100, scored["score"] + WISHLIST_BONUS)
                scored["notes"] = "; ".join(n for n in (scored["notes"], "on your wishlist") if n)
            pay = salary.parse(j.get("salary"))
            if salary.below_expectation(pay, self.pay):
                scored["notes"] = "; ".join(n for n in (scored["notes"], "pay range is below your expectation") if n)
            if for_review:
                if scored["weight"] < self.review_min:
                    drops["title"] += 1
                    discard(j, "title", "TITLE_UNMATCHED", f"keyword weight {scored['weight']}")
                    continue
            elif scored["score"] < self.min_pre:
                drops["low_score"] += 1; discard(j, "pre-score", "LOW_PRE_SCORE", str(scored["score"])); continue
            where = j["location"]
            if j["remote"] and j["region"] and j["region"].lower() not in where.lower():
                where = f"{where} ({j['region']})"
            key = db.dedupe_key(j["company"], j["title"], where)
            # The same role is often posted once per spelling of a city; keep one per location tier.
            run_key = db.dedupe_key(j["company"], j["title"], place["label"])
            if run_key in seen:
                drops["duplicate_in_run"] += 1; discard(j, "dedupe", "DUPLICATE_IN_RUN"); continue
            seen.add(run_key)
            unclear = "region not stated" in place["note"]
            candidates.append({**j, "location": where[:200], "key": key, "pre_score": scored["score"],
                               "weight": scored["weight"], "tier": place["priority"], "tier_label": place["label"],
                               "notes": scored["notes"], "pay": pay, "decision": "review" if for_review else "new",
                               "eligibility": "check" if unclear else "eligible",
                               "eligibility_reason": "remote, region not stated" if unclear else None})

        # keep only the strongest few review jobs, so that list stays worth reading
        reviews = sorted((c for c in candidates if c["decision"] == "review"), key=lambda c: -c["weight"])
        for c in reviews[REVIEW_CAP:]:
            drops["title"] += 1
            discard(c, "title", "TITLE_UNMATCHED", "over the review limit for this run")
        over_cap = {id(c) for c in reviews[REVIEW_CAP:]}
        return [c for c in candidates if id(c) not in over_cap], drops


def fetch(wanted: set[str], companies: dict, search: dict, keep_for) -> tuple[list[dict], dict, list[str], list[dict]]:
    """Fetch every wanted source concurrently. One failing source never stops the run.

    Returns (postings, count per source, errors, one state per fetch). A state says whether the
    fetch was complete and, for a company board, which postings are live on it.
    """
    tasks = {}
    fetched: dict[str, int] = {}
    errors: list[str] = []
    raw: list[dict] = []
    states: list[dict] = []
    with ThreadPoolExecutor(10) as pool:
        for name, fn in BOARDS.items():
            if name in wanted:
                extra = {"tags": tuple(search["source_tags"][name])} if search["source_tags"].get(name) else {}
                tasks[pool.submit(fn, **extra)] = (name, name)
        for kind, fn in ATS.items():
            if kind in wanted:
                for token, display in (companies.get(kind) or {}).items():
                    tasks[pool.submit(fn, token, display, keep_for(kind, display))] = (kind, f"{kind}:{token}")
        for fut in as_completed(tasks):
            source, label = tasks[fut]
            try:
                jobs = fut.result()
            except Exception as e:
                errors.append(f"{label}: {type(e).__name__}: {e}")
                states.append({"source": source, "board": label, "complete": False, "live": None, "kept": 0,
                               "error": f"{type(e).__name__}: {e}"[:200]})
                continue
            if label != source:               # a company board: remember which one each posting came from
                for j in jobs:
                    j["board"] = label
            states.append({"source": source, "board": label, "complete": getattr(jobs, "complete", None),
                           "live": getattr(jobs, "live", None), "kept": len(jobs), "error": None})
            fetched[source] = fetched.get(source, 0) + len(jobs)
            raw.extend(jobs)
    return raw, fetched, errors, states


def store(con, candidates: list[dict], campaign: str, dry_run: bool, discard, drops: dict) -> tuple[list, list, list]:
    """Store screened candidates that are new; note reposts and changed descriptions of known ones.

    Shared by the feed search and by site_search.py (LinkedIn, Naukri). Returns (added, changed, reposted).
    The caller owns the transaction.
    """
    added, changed, reposted = [], [], []
    for c in sorted(candidates, key=lambda c: (-c["pre_score"], c["tier"])):
        known = con.execute("SELECT id, company, title, url, closed_at, match_notes FROM jobs "
                            "WHERE dedupe_key = ? OR url = ?", (c["key"], c["url"])).fetchone()
        if known and known["closed_at"] and known["url"] != c["url"]:
            # the same role at the same place, posted again under a new address
            drops["already_in_tracker"] += 1
            discard(c, "dedupe", "ALREADY_IN_TRACKER", "reposted")
            reposted.append({"job_id": known["id"], "company": known["company"], "title": known["title"]})
            if not dry_run:
                note = "; ".join(n for n in (known["match_notes"], f"reposted {db.now()[:10]}") if n)
                con.execute("UPDATE jobs SET url = ?, posted_date = ?, closed_at = NULL, missing_fetches = 0, "
                            "board = COALESCE(?, board), match_notes = ? WHERE id = ?",
                            (c["url"], c["posted"], c.get("board"), note, known["id"]))
                if hygiene.note_change(con, known["id"], c["description"]):
                    changed.append({"job_id": known["id"], "company": known["company"], "title": known["title"]})
            continue
        if known:
            drops["already_in_tracker"] += 1
            discard(c, "dedupe", "ALREADY_IN_TRACKER")
            if not dry_run:
                if c.get("board"):
                    con.execute("UPDATE jobs SET board = COALESCE(board, ?) WHERE id = ?", (c["board"], known["id"]))
                if hygiene.note_change(con, known["id"], c["description"]):
                    changed.append({"job_id": known["id"], "company": known["company"], "title": known["title"]})
            continue
        job_id = None
        earlier = hygiene.earlier_posting(con, c["company"], c["title"])
        if earlier:
            seen = f"reposted; first seen {earlier['first_seen'][:10]}"
            if earlier["applied_at"]:
                seen += f", you applied to that posting on {earlier['applied_at'][:10]} ({earlier['status']})"
            c["notes"] = "; ".join(n for n in (c["notes"], seen) if n)
            reposted.append({"job_id": None, "company": c["company"], "title": c["title"],
                             "earlier_job_id": earlier["id"]})
        pay = c.get("pay") or {}
        if not dry_run:
            job_id = con.execute(
                "INSERT INTO jobs (company, title, location, remote, url, source, description, posted_date, "
                "salary, match_notes, decision, dedupe_key, first_seen, pre_score, location_tier, "
                "campaign, eligibility, eligibility_reason, board, description_hash, repost_of, "
                "salary_min, salary_max, salary_currency, salary_period) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["company"], c["title"], c["location"], int(c["remote"]), c["url"], c["source"],
                 c["description"], c["posted"], c["salary"], c["notes"] or None, c["decision"], c["key"],
                 db.now(), c["pre_score"], c["tier"], campaign, c["eligibility"],
                 c["eligibility_reason"], c.get("board"), hygiene.description_hash(c["description"]),
                 earlier["id"] if earlier else None, pay.get("min"), pay.get("max"), pay.get("currency"),
                 pay.get("period"))).lastrowid
        added.append({"job_id": job_id, "pre_score": c["pre_score"], "company": c["company"],
                      "title": c["title"], "location": c["location"], "tier": c["tier_label"],
                      "source": c["source"], "notes": c["notes"], "url": c["url"],
                      "decision": c["decision"], "eligibility": c["eligibility"]})
    return added, changed, reposted


def browser_sites(cfg) -> dict:
    """Sites read in the user's own browser rather than fetched here (LinkedIn, Naukri)."""
    from sources import sites
    chosen = sites.enabled(cfg)
    if not chosen:
        return {}
    return {"sites": chosen, "next": "These are read in the browser: site_search.py plan, then "
                                     "site_search.py import with the cards read from each page."}


def load_companies() -> dict:
    """The shipped company boards plus the user's own (config/companies.local.json)."""
    companies = config._read(config.shipped_companies())
    if companies is None:
        raise config.ConfigError("Missing config/companies.json.")
    local = config._read(config.config_dir() / "companies.local.json") or {}
    merged = {k: (dict(v) if isinstance(v, dict) else v) for k, v in companies.items()}
    for kind, boards in local.items():
        if isinstance(boards, dict):
            merged[kind] = {**(merged.get(kind) or {}), **boards}
    return merged


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Search job sources and store new matches")
    ap.add_argument("--sources", default="all",
                    help="comma list of: " + ", ".join([*BOARDS, *ATS]) + " (default all)")
    ap.add_argument("--campaign", default="default", help="which search profile in config/searches to use")
    ap.add_argument("--top", type=int, default=25, help="how many new jobs to list in the summary")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--why", metavar="TEXT", help="explain what happened to matching postings, then exit")
    args = ap.parse_args()

    if args.why:
        print(json.dumps(why(args.why), indent=2, ensure_ascii=False))
        return 0

    try:
        cfg = config.load(args.campaign)
        companies = load_companies()
    except config.ConfigError as e:
        sys.exit(str(e))
    problems = config.search_problems(cfg)
    if problems:
        sys.exit("The search did not run: the config has errors. Run: uv run python scripts/config.py validate\n"
                 + "\n".join(f"  {e['file']}: {e['key']}: {e['problem']}" for e in problems))
    search = cfg.search
    wanted = set(BOARDS) | set(ATS) if args.sources == "all" else {s.strip() for s in args.sources.split(",")}
    unknown = wanted - set(BOARDS) - set(ATS)
    if unknown:
        sys.exit(f"Unknown source(s): {', '.join(sorted(unknown))}")

    screen = Screen(cfg)
    raw, fetched, errors, states = fetch(wanted, companies, search, screen.keep_for)
    filtered_at_source = len(screen.log)
    candidates, drops = screen.run(raw, dt.date.today())
    log, discard = screen.log, screen.discard

    # ---- store what is new
    con = db.connect()
    upkeep = {"closed": [], "reopened": [], "suspect": [], "incomplete": []}
    try:
        with con:
            added, changed, reposted = store(con, candidates, cfg.campaign, args.dry_run, discard, drops)
            if not args.dry_run:
                hygiene.adopt_boards(con, companies, ATS)
                upkeep = hygiene.record_sources(con, states)
    finally:
        con.close()

    by_tier: dict[str, int] = {}
    for a in added:
        by_tier[a["tier"]] = by_tier.get(a["tier"], 0) + 1
    new = [a for a in added if a["decision"] == "new"]
    summary = {
        "dry_run": args.dry_run,
        "campaign": cfg.campaign,
        "fetched_by_source": dict(sorted(fetched.items())),
        "fetched_total": len(raw),
        "filtered_at_source": filtered_at_source,
        "dropped": drops,
        "new_jobs": len(added),
        "for_review": len(added) - len(new),
        "new_by_location": by_tier,
        "errors": errors,
        "config_warnings": cfg.warnings,
        "sources_incomplete": sorted(s["board"] for s in states if s["complete"] is False and not s["error"]),
        "sources_suspect": upkeep["suspect"],
        "closed": upkeep["closed"],
        "reopened": upkeep["reopened"],
        "reposted": reposted,
        "changed_since_scored": changed,
        "browser_sites": browser_sites(cfg),
        "top": new[:args.top],
        "review": [a for a in added if a["decision"] == "review"],
    }
    logs = db.DATA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    (logs / f"search-{stamp}.json").write_text(
        json.dumps({**summary, "top": added}, indent=2, ensure_ascii=False), encoding="utf-8")
    header = {"run": stamp, "campaign": cfg.campaign, "profile_hash": profile_hash(search), "dry_run": args.dry_run,
              "discarded": len(log)}
    (logs / f"search-{stamp}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in [header, *log]) + "\n", encoding="utf-8")
    prune_logs(logs)
    summary["discard_log"] = str(logs / f"search-{stamp}.jsonl")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
