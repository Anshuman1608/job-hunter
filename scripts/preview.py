"""Show what a search profile keeps and drops, before it is relied on. Stores nothing in the tracker.

    uv run python scripts/preview.py                # fetch (or reuse a recent fetch) and report
    uv run python scripts/preview.py --refresh      # fetch again
    uv run python scripts/preview.py --confirm      # the user is satisfied: mark the profile confirmed

The fetch is kept in data/cache/ for a few hours, so the profile can be edited and previewed
again in seconds. The report lists the best postings kept and, more importantly, postings the
title filter dropped, with the term responsible: a wrong exclude term is otherwise invisible.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys

import config
import db
import search as search_mod

CACHE_HOURS = 6
NOT_FETCHED = "not-fetched:"


def cache_path(campaign: str):
    return db.DATA / "cache" / f"postings-{campaign}.json"


def fetch_key(cfg: config.Config, sources: list[str]) -> str:
    """Changes whenever something that shapes the fetch changes: where the user can work, tags, sources."""
    shape = {"home": cfg.prefs.get("home"), "tiers": cfg.prefs["locations"]["tiers"],
             "tags": cfg.search["source_tags"], "sources": sources}
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def fetch(cfg: config.Config, wanted: set[str]) -> dict:
    """Fetch every posting the user could take by location, whatever its title."""
    screen = search_mod.Screen(cfg)
    seen: list[dict] = []

    def keep_for(kind, company):
        inner = screen.keep_for(kind, company, titles_too=False)

        def keep(title, location, remote, region):
            verdict = inner(title, location, remote, region)
            if verdict:     # remember the title even when the source will not fetch its description
                seen.append({"company": company, "title": title, "location": location, "remote": bool(remote),
                             "region": region, "source": kind})
            return verdict
        return keep

    raw, fetched, errors, _states = search_mod.fetch(wanted, search_mod.load_companies(), cfg.search, keep_for)
    return {"fetched_at": dt.datetime.now().isoformat(timespec="seconds"), "key": fetch_key(cfg, sorted(wanted)),
            "fetched_by_source": dict(sorted(fetched.items())), "errors": errors,
            "outside_location": len(screen.log), "postings": raw, "seen": seen}


def load_cache(cfg: config.Config, wanted: set[str], refresh: bool) -> tuple[dict, bool]:
    path = cache_path(cfg.campaign)
    if not refresh and path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            age = dt.datetime.now() - dt.datetime.fromisoformat(cached["fetched_at"])
            if cached.get("key") == fetch_key(cfg, sorted(wanted)) and age < dt.timedelta(hours=CACHE_HOURS):
                return cached, False
        except (ValueError, KeyError):
            pass
    cached = fetch(cfg, wanted)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")
    return cached, True


def preview(cfg: config.Config, cached: dict, top: int) -> dict:
    postings = list(cached["postings"])
    have = {(p["company"], p["title"], p["location"]) for p in postings}
    stubs = 0
    for s in cached["seen"]:      # titles whose description the source did not fetch
        key = (s["company"], s["title"], s["location"])
        if key not in have:
            have.add(key)
            stubs += 1
            postings.append({**s, "url": NOT_FETCHED, "description": "", "posted": None, "salary": None})

    screen = search_mod.Screen(cfg)
    candidates, drops = screen.run(postings, dt.date.today())
    kept = sorted((c for c in candidates if c["decision"] == "new"), key=lambda c: (-c["pre_score"], c["tier"]))
    review = sorted((c for c in candidates if c["decision"] == "review"), key=lambda c: -c["weight"])

    def row(c):
        out = {"pre_score": c["pre_score"], "company": c["company"], "title": c["title"],
               "location": c["location"], "tier": c["tier_label"], "source": c["source"], "notes": c["notes"]}
        if c["url"] == NOT_FETCHED:
            out["notes"] = "; ".join(n for n in (c["notes"], "description not fetched yet, score is from the title") if n)
        return out

    # postings the title filter dropped, best keyword fit first: the ones most likely to be a mistake
    described = {(p["company"], p["title"], p["location"]): p.get("description") or "" for p in postings}
    by_title = [r for r in screen.log if r["stage"] == "title"]
    for r in by_title:
        r["weight"] = screen.scorer.keyword_weight(
            r["title"], described.get((r["company"], r["title"], r["location"]), ""))[1]
    by_title.sort(key=lambda r: -r["weight"])
    terms: dict[str, dict] = {}
    for r in by_title:
        if r["reason"] == "TITLE_EXCLUDED":
            t = terms.setdefault(r["term"], {"term": r["term"], "dropped": 0, "examples": []})
            t["dropped"] += 1
            if len(t["examples"]) < 3 and r["title"] not in t["examples"]:
                t["examples"].append(r["title"])
    by_tier: dict[str, int] = {}
    for c in kept:
        by_tier[c["tier_label"]] = by_tier.get(c["tier_label"], 0) + 1

    notes = []
    if not kept:
        notes.append("Nothing passes. Look at dropped_by_title and the drop counts: the title lists may be too "
                     "narrow, the keywords too few, or the locations too tight.")
    elif len(kept) > 400:
        notes.append("A very long list. Consider narrowing the general (base) titles or raising min_pre_score.")
    if stubs:
        notes.append(f"{stubs} titles came without a description (the source fetches one only for titles the "
                     "profile matched when the fetch ran). After changing the title lists, run --refresh for exact scores.")
    made = cfg.search.get("generated_from") or {}
    return {
        "campaign": cfg.campaign,
        "confirmed": made.get("confirmed") if made else None,
        "fetched_at": cached["fetched_at"],
        "fetched_by_source": cached["fetched_by_source"],
        "postings_in_your_locations": len(postings),
        "outside_your_locations": cached["outside_location"],
        "kept": len(kept),
        "kept_by_location": by_tier,
        "for_review": len(review),
        "dropped": {k: v for k, v in drops.items() if k != "already_in_tracker"},
        "best": [row(c) for c in kept[:top]],
        "review": [row(c) for c in review[:5]],
        "dropped_by_title": [{"company": r["company"], "title": r["title"], "location": r["location"],
                              "why": "excluded by the term" if r["reason"] == "TITLE_EXCLUDED" else "matched no title list",
                              "term": r["term"], "keyword_weight": r["weight"]} for r in by_title[:top]],
        "exclude_terms": sorted(terms.values(), key=lambda t: -t["dropped"])[:20],
        "errors": cached["errors"],
        "config_warnings": cfg.warnings,
        "notes": notes,
    }


def confirm(cfg: config.Config) -> dict:
    """Record that the user has seen the preview and accepted this search profile."""
    if not cache_path(cfg.campaign).exists():
        raise config.ConfigError("Run the preview and show it to the user before confirming.")
    path = config.config_dir() / "searches" / f"{cfg.campaign}.json"
    data = config._read(path)
    if data is None:
        raise config.ConfigError(f"There is no config/searches/{cfg.campaign}.json to confirm; "
                                 "v1 files need config.py migrate first.")
    made = data.get("generated_from") if isinstance(data.get("generated_from"), dict) else {}
    made["confirmed"] = dt.date.today().isoformat()
    state = config.resume_state(cfg.prefs, cfg.search)
    current = config.file_sha256(state["resume"]) if state["resume"] else config.resume_meta().get("sha256")
    if current:
        made["resume_sha256"] = current
    data["generated_from"] = made
    config._write(path, data)
    return {"confirmed": made["confirmed"], "file": f"searches/{cfg.campaign}.json"}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Preview what a search profile keeps and drops")
    ap.add_argument("--campaign", default="default")
    ap.add_argument("--sources", default="all", help="comma list of sources (default all)")
    ap.add_argument("--refresh", action="store_true", help="fetch again instead of using the recent fetch")
    ap.add_argument("--top", type=int, default=15, help="how many kept and dropped postings to list")
    ap.add_argument("--confirm", action="store_true", help="mark the search profile as confirmed by the user")
    args = ap.parse_args()
    try:
        cfg = config.load(args.campaign)
        problems = config.search_problems(cfg)
        if problems:
            print(json.dumps({"error": "The config has errors; fix them first (config.py validate).",
                              "errors": problems}, indent=2, ensure_ascii=False))
            return 1
        if args.confirm:
            out = confirm(cfg)
        else:
            everything = set(search_mod.BOARDS) | set(search_mod.ATS)
            wanted = everything if args.sources == "all" else {s.strip() for s in args.sources.split(",")}
            if wanted - everything:
                raise config.ConfigError(f"Unknown source(s): {', '.join(sorted(wanted - everything))}")
            cached, fresh = load_cache(cfg, wanted, args.refresh)
            out = {"fresh_fetch": fresh, **preview(cfg, cached, args.top)}
    except config.ConfigError as e:
        print(json.dumps({"error": str(e)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
