"""Record real job postings as a test fixture, and the v1 search result for them.

    uv run python tests/record_fixture.py            # fetch live postings, write postings.jsonl
    uv run python tests/record_fixture.py --golden   # write golden_v1.json from the current code

The fixture pins how the search behaves. Re-record it only on purpose: the golden file must
come from code whose behaviour is known to be right.

Descriptions are not stored. Each one is reduced to the parts the filters read: the skill
and tool words it mentions, and its "N years of experience" phrases. The recorder checks
that the reduced text scores exactly like the full text before writing anything.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(Path(__file__).parent)]

import helpers  # noqa: E402

TARGET = 2000
GREENHOUSE_BOARDS = 12       # each kept posting costs one extra request there
SEED = 20261211

# Words other personas would search for, so the fixture also serves tests beyond the v1 persona.
EXTRA_TERMS = [
    "java", "spring", "spring boot", "kotlin", "scala", "go", "golang", "rust", "c#", ".net", "php", "ruby",
    "rails", "swift", "android", "ios", "flutter", "react native", "angular", "vue", "html", "css",
    "product management", "product manager", "roadmap", "user research", "okrs", "go-to-market",
    "figma", "design systems", "ux", "ui", "prototyping", "tableau", "power bi", "looker", "dbt", "excel",
    "statistics", "seo", "sem", "content marketing", "crm", "hubspot", "b2b", "saas", "account management",
    "negotiation", "pipeline", "quota", "accounting", "financial modelling", "recruiting", "sourcing",
    "german", "french", "spanish", "japanese", "english",
]


def persona():
    """The v1 test persona, loaded the way the scripts load it."""
    import os
    os.environ["JOB_HUNTER_CONFIG"] = str(helpers.CONFIG)
    import config
    return config.load()


def term_patterns() -> list[tuple[str, re.Pattern]]:
    search = persona().search
    terms = {t.lower() for group in search["vocabulary"] for t in group}
    terms |= {t.lower() for key in ("strong", "related", "base") for t in search["titles"][key]}
    terms |= {t.lower() for t in EXTRA_TERMS}
    terms |= {k.lower() for k in search["keywords"]}
    for other in (helpers.FIXTURES / "personas").glob("*/searches/*.json"):   # the other test personas
        terms |= {k.lower() for k in json.loads(other.read_text(encoding="utf-8"))["keywords"]}
    return [(t, re.compile(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])")) for t in sorted(terms)]


def reduce_description(text: str, patterns) -> str:
    import matching
    low = (text or "").lower()
    found = [t for t, p in patterns if p.search(low)]
    years = [m.group(0).strip() for m in matching._YEARS.finditer(text or "")]
    lines = []
    if found:
        lines.append("Mentions: " + "; ".join(found))
    lines += years
    return "\n".join(lines)


def fetch_all() -> list[dict]:
    import matching
    from sources.ats import ATS
    from sources.boards import BOARDS

    cfg = persona()
    companies = json.loads((ROOT / "config" / "companies.json").read_text(encoding="utf-8"))
    titles, places = matching.TitleFilter(cfg.search), matching.LocationMatcher(cfg.prefs)
    rng = random.Random(SEED)

    def passes(title, location, remote, region):
        return titles.level(title) > 0 and places.classify(location, remote, region) is not None

    def greenhouse_keep(title, location, remote, region):  # a description costs a request: keep few
        return passes(title, location, remote, region) or rng.random() < 0.03

    everything = lambda *a: True
    tasks, raw = {}, []
    with ThreadPoolExecutor(10) as pool:
        for name, fn in BOARDS.items():
            extra = {"tags": tuple(cfg.search["source_tags"][name])} if cfg.search["source_tags"].get(name) else {}
            tasks[pool.submit(fn, **extra)] = name
        for kind in ("lever", "ashby"):
            for token, display in companies[kind].items():
                tasks[pool.submit(ATS[kind], token, display, everything)] = f"{kind}:{token}"
        for token, display in list(companies["greenhouse"].items())[:GREENHOUSE_BOARDS]:
            tasks[pool.submit(ATS["greenhouse"], token, display, greenhouse_keep)] = f"greenhouse:{token}"
        for fut in as_completed(tasks):
            try:
                jobs = fut.result()
                raw.extend(jobs)
                print(f"  {tasks[fut]}: {len(jobs)}", file=sys.stderr)
            except Exception as e:
                print(f"  {tasks[fut]}: FAILED {type(e).__name__}: {e}", file=sys.stderr)
    return [j for j in raw if j["company"] and j["title"] and j["url"]]


def record() -> int:
    import matching
    cfg = persona()
    titles, places = matching.TitleFilter(cfg.search), matching.LocationMatcher(cfg.prefs)
    scorer = matching.PreScorer(cfg.search, cfg.profile.get("experience_years", 0))
    patterns = term_patterns()

    raw = fetch_all()
    print(f"fetched {len(raw)} postings", file=sys.stderr)

    def stage(j):
        level = titles.level(j["title"])
        if not level:
            return "title"
        place = places.classify(j["location"], j["remote"], j["region"])
        return "scored" if place else "location"

    rng = random.Random(SEED)
    groups: dict[str, list[dict]] = {"scored": [], "location": [], "title": []}
    for j in raw:
        groups[stage(j)].append(j)
    for g in groups.values():
        rng.shuffle(g)
    # Postings that reach the scorer matter most; then the two kinds of early drop.
    take = {"scored": min(len(groups["scored"]), 900)}
    rest = TARGET - take["scored"]
    take["location"] = min(len(groups["location"]), rest // 2)
    take["title"] = min(len(groups["title"]), rest - take["location"])
    chosen = [j for name in ("scored", "location", "title") for j in groups[name][:take[name]]]
    rng.shuffle(chosen)

    out, mismatches = [], 0
    for j in chosen:
        reduced = dict(j)
        reduced["description"] = reduce_description(j["description"], patterns)
        reduced["url"] = f"https://jobs.example/{j['source']}/{hashlib.sha1(j['url'].encode()).hexdigest()[:12]}"
        level = titles.level(j["title"])
        place = places.classify(j["location"], j["remote"], j["region"])
        if level and place:
            if scorer.score(j["title"], j["description"], level, place) != \
               scorer.score(j["title"], reduced["description"], level, place):
                mismatches += 1
                continue  # leave out anything the reduction would score differently
        out.append(reduced)

    header = {"recorded_on": dt.date.today().isoformat(), "postings": len(out),
              "note": "Real postings with descriptions reduced to the words the filters read. See record_fixture.py."}
    helpers.POSTINGS.write_text(
        "\n".join([json.dumps(header)] + [json.dumps(j, ensure_ascii=False, sort_keys=True) for j in out]) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"written": len(out), "left_out_for_score_mismatch": mismatches,
                      "by_stage": {k: take[k] for k in take},
                      "by_source": {s: sum(1 for j in out if j["source"] == s) for s in sorted({j["source"] for j in out})},
                      "bytes": helpers.POSTINGS.stat().st_size}, indent=2))
    return 0


def golden() -> int:
    import os
    today, postings = helpers.load_postings()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["JOB_HUNTER_DATA"] = str(Path(tmp) / "data")
        code, summary, added = helpers.run_search(postings, today)
    assert code == 0, summary
    fields = ("job_id", "pre_score", "company", "title", "location", "tier", "source", "notes", "url")
    added = [{k: a[k] for k in fields} for a in added]     # the fields the v1 result recorded
    keep = ("fetched_by_source", "fetched_total", "dropped", "new_jobs", "new_by_location", "errors")
    helpers.GOLDEN.write_text(json.dumps({"summary": {k: summary[k] for k in keep}, "added": added},
                                         indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: summary[k] for k in keep}, indent=2))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden", action="store_true")
    sys.exit(golden() if ap.parse_args().golden else record())
