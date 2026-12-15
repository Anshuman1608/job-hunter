"""LinkedIn and Naukri: search pages to open in the browser, and storing the jobs read from them.

These sites need the user's own sign-in and are read in the visible browser window, never fetched
by a script. The steps, which the job-hunt skill follows:

    uv run python scripts/site_search.py plan                       # which search pages to open
    uv run python scripts/site_search.py extractor --site linkedin  # the read-only page script for the cards
      ... open each page, run the script with browser_evaluate, save its result to data/inbox/<file>.json
    uv run python scripts/site_search.py import --site linkedin --file data/inbox/<file>.json
    uv run python scripts/site_search.py describe --job-id 12 --file data/inbox/job-12.json

`import` runs the cards through the same filters, pre-score and duplicate checks as search.py, so a
LinkedIn job is judged exactly like one from a company board. `describe` stores a posting's full text,
read from its own page, before Claude scores it. Output is JSON.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import config
import db
import hygiene
import search
from sources import sites


class SiteSearchError(Exception):
    pass


def out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def inbox() -> Path:
    folder = db.DATA / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _load(cfg_campaign: str) -> config.Config:
    cfg = config.load(cfg_campaign)
    problems = config.search_problems(cfg)
    if problems:
        raise SiteSearchError("The config has errors; run config.py validate. "
                              + "; ".join(f"{e['file']}: {e['key']}: {e['problem']}" for e in problems))
    return cfg


def _which(cfg, site: str) -> dict[str, str]:
    chosen = sites.enabled(cfg)
    if site == "all":
        return chosen
    if site not in sites.SITES:
        raise SiteSearchError(f"Unknown site '{site}'. Known: {', '.join(sites.SITES)}.")
    mode = (cfg.prefs.get("sites") or {}).get(site)
    if mode == "off":
        raise SiteSearchError(f"{sites.SITES[site]['label']} is turned off in preferences (sites).")
    if mode is None:
        raise SiteSearchError(f"{sites.SITES[site]['label']} is not in preferences (sites). Add it first, e.g. "
                              f"onboard.py site --site {site} --mode {sites.SITES[site]['default_mode']}.")
    return {site: mode}


# ---------------------------------------------------------------- commands

def cmd_plan(a) -> dict:
    cfg = _load(a.campaign)
    chosen = _which(cfg, a.site)
    if not chosen:
        return {"sites": [], "note": "No browser job sites are switched on. To use LinkedIn or Naukri, run "
                                     "onboard.py site --site linkedin --mode assisted (or naukri)."}
    plan = []
    for site, mode in chosen.items():
        info = sites.SITES[site]
        plan.append({
            "site": site, "label": info["label"], "mode": mode, "terms": info["note"],
            "pages": sites.search_urls(site, cfg, easy_apply=a.easy_apply)[:a.max_pages],
            "extractor": str(sites.EXTRACT / info["extractors"]["search"]),
            "save_cards_to": str(inbox() / f"{site}-<page number>.json"),
        })
    return {"campaign": cfg.campaign, "queries": sites.queries(cfg), "sites": plan,
            "how": ["Open each page in the browser. If the site asks you to sign in, ask the user to sign in in that "
                    "window; never type a password.",
                    "Run the extractor file's text with browser_evaluate; it only reads the page.",
                    "Write the returned list, as it is, to the save_cards_to file.",
                    "Run site_search.py import --site <site> --file <that file>.",
                    "Read a few pages a day at most and stop at any check that asks if you are human."]}


def cmd_extractor(a) -> str:
    return sites.extractor(a.site, a.kind)


def _read_json(path: str):
    p = Path(path)
    if not p.exists():
        raise SiteSearchError(f"No file at {path}.")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise SiteSearchError(f"{path} is not JSON: {e}") from e


def cards_from(data) -> list[dict]:
    """The browser tool may return the list itself, or wrap it ({"result": [...]}, {"cards": [...]})."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return []
    if isinstance(data, dict):
        for key in ("cards", "jobs", "result", "results"):
            if key in data:
                return cards_from(data[key])
        return [data] if data.get("url") else []
    return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []


def import_cards(site: str, cards: list[dict], cfg, dry_run: bool = False, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    screen = search.Screen(cfg)
    raw, unreadable, applied_on_site = [], 0, []
    for card in cards:
        posting = sites.normalize(site, card, today)
        if posting is None:
            unreadable += 1
            continue
        if card.get("already_applied"):
            applied_on_site.append({"company": posting["company"], "title": posting["title"], "url": posting["url"]})
            screen.discard(posting, "site", "ALREADY_APPLIED_ON_SITE")
            continue
        raw.append(posting)
    candidates, drops = screen.run(raw, today)
    con = db.connect()
    try:
        with con:
            added, changed, reposted = search.store(con, candidates, cfg.campaign, dry_run, screen.discard, drops)
    finally:
        con.close()
    logs = db.DATA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    header = {"run": stamp, "campaign": cfg.campaign, "source": site, "dry_run": dry_run,
              "profile_hash": search.profile_hash(cfg.search), "discarded": len(screen.log)}
    log_file = logs / f"search-{stamp}-{site}.jsonl"
    log_file.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [header, *screen.log]) + "\n",
                        encoding="utf-8")
    return {"site": site, "dry_run": dry_run, "cards": len(cards), "unreadable": unreadable,
            "already_applied_on_site": applied_on_site, "dropped": drops, "new_jobs": len(added),
            "changed_since_scored": changed, "reposted": reposted, "added": added,
            "discard_log": str(log_file),
            "next": "Open each new job (tracker.py job --job-id N gives its link), read the full posting with "
                    "the job extractor, store it with site_search.py describe, then score it."
                    if added else "Nothing new to score from these cards."}


def cmd_import(a) -> dict:
    cfg = _load(a.campaign)
    _which(cfg, a.site)
    cards = cards_from(_read_json(a.file))
    if not cards:
        raise SiteSearchError(f"No job cards in {a.file}. Save the list that the extractor returned, as it is.")
    return import_cards(a.site, cards, cfg, a.dry_run)


def cmd_describe(a) -> dict:
    """Store the full text of one posting, read from its own page."""
    data = _read_json(a.file) if a.file.lower().endswith(".json") else {
        "description": Path(a.file).read_text(encoding="utf-8", errors="replace")}
    if isinstance(data, dict) and "result" in data and isinstance(data["result"], (dict, str)):
        data = data["result"] if isinstance(data["result"], dict) else json.loads(data["result"])
    if not isinstance(data, dict):
        raise SiteSearchError("Expected the object that the job extractor returns.")
    text = (data.get("description") or "").strip()
    if len(text) < 80:
        raise SiteSearchError("That page gave almost no description. Check the posting is open and you are signed "
                              "in, then read it again.")
    con = db.connect()
    try:
        with con:
            job = con.execute("SELECT id, company, title, url, description FROM jobs WHERE id = ?",
                              (a.job_id,)).fetchone()
            if not job:
                raise SiteSearchError(f"No job with id {a.job_id}.")
            warnings = []
            title = (data.get("title") or "").strip()
            if title and title.lower() not in job["title"].lower() and job["title"].lower() not in title.lower():
                warnings.append(f'The page title "{title[:120]}" differs from the stored title "{job["title"]}". '
                                "Check this is the same posting before scoring.")
            if data.get("already_applied"):
                warnings.append("The page says the user has already applied to this posting.")
            header = [line for line in (job["description"] or "").splitlines()
                      if line.startswith(("Experience:", "Work mode:", "Skills:"))]
            full = "\n".join([*header, text])[:15000]
            scored_changed = hygiene.note_change(con, a.job_id, full)
            con.execute("UPDATE jobs SET description = ?, description_hash = ? WHERE id = ?",
                        (full, hygiene.description_hash(full), a.job_id))
    finally:
        con.close()
    return {"job_id": a.job_id, "characters": len(full), "changed_since_scored": scored_changed,
            "apply_buttons": data.get("apply_buttons") or [], "warnings": warnings}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="LinkedIn and Naukri searches, read in the user's own browser")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="the search pages to open, built from your config")
    p.add_argument("--site", default="all", help="linkedin, naukri or all (default: every site switched on)")
    p.add_argument("--campaign", default="default")
    p.add_argument("--easy-apply", action="store_true", help="LinkedIn: only jobs that apply on LinkedIn itself")
    p.add_argument("--max-pages", type=int, default=6, help="most pages per site (default 6)")
    p = sub.add_parser("extractor", help="print the read-only page script for browser_evaluate")
    p.add_argument("--site", required=True, choices=sorted(sites.SITES))
    p.add_argument("--kind", default="search", choices=("search", "job"))
    p = sub.add_parser("import", help="store the job cards read from a search page")
    p.add_argument("--site", required=True, choices=sorted(sites.SITES))
    p.add_argument("--file", required=True)
    p.add_argument("--campaign", default="default")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("describe", help="store a posting's full description, read from its own page")
    p.add_argument("--job-id", type=int, required=True)
    p.add_argument("--file", required=True, help="the job extractor's result (.json) or the text (.txt)")
    a = ap.parse_args()
    try:
        result = {"plan": cmd_plan, "extractor": cmd_extractor, "import": cmd_import,
                  "describe": cmd_describe}[a.command](a)
    except (SiteSearchError, sites.SiteError, config.ConfigError) as e:
        out({"error": str(e)})
        return 1
    if isinstance(result, str):
        print(result)
    else:
        out(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
