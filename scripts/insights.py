"""Analytics on the job search, and a resume gap report.

    uv run python scripts/insights.py              # both
    uv run python scripts/insights.py funnel       # where applications get replies
    uv run python scripts/insights.py gaps         # skills that good-fit jobs ask for and the resume lacks
    uv run python scripts/insights.py feedback     # what the user's own choices say about the search profile

Prints JSON. Every rate comes with its sample size; with few applications the rates mean little.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys

import config
import db
from matching import TitleFilter


def pattern(terms: list) -> re.Pattern:
    body = "|".join(re.escape(t.lower()) for t in sorted(terms, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])")


def rate(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def funnel(con, prefs: dict, search: dict) -> dict:
    titles = TitleFilter(search)
    labels = search["titles"]["labels"]
    role_kind = {3: labels["strong"], 2: labels["related"], 1: labels["base"], 0: "Other"}
    tiers = {t["priority"]: t["label"] for t in prefs["locations"]["tiers"]}
    apps = db.applications(con, "a.status != 'apply_failed'")
    reached: dict[int, set] = {}
    first_reply: dict[int, str] = {}
    for r in con.execute("SELECT application_id, new_status, changed_at FROM status_history ORDER BY changed_at"):
        reached.setdefault(r["application_id"], set()).add(r["new_status"])
        if r["new_status"] in db.RESPONDED:
            first_reply.setdefault(r["application_id"], r["changed_at"])
    tier_of = {r["id"]: r["location_tier"] for r in con.execute("SELECT id, location_tier FROM jobs")}

    def group(key_fn) -> list[dict]:
        buckets: dict[str, dict] = {}
        for a in apps:
            b = buckets.setdefault(key_fn(a), {"applied": 0, "replied": 0, "interviews": 0, "rejected": 0, "waiting": 0})
            got = reached.get(a["app_id"], set())
            b["applied"] += 1
            b["replied"] += bool(got & set(db.RESPONDED))
            b["interviews"] += bool(got & set(db.REACHED_INTERVIEW))
            b["rejected"] += a["status"] == "rejected"
            b["waiting"] += a["status"] in db.WAITING
        rows = [{"group": k, **v, "reply_rate_pct": rate(v["replied"], v["applied"]),
                 "interview_rate_pct": rate(v["interviews"], v["applied"])} for k, v in buckets.items()]
        return sorted(rows, key=lambda r: -r["applied"])

    def score_band(a) -> str:
        s = a["match_score"]
        return "not scored" if s is None else "90+" if s >= 90 else "80-89" if s >= 80 else "70-79" if s >= 70 else "below 70"

    waits = [db.days_since(a["applied_at"]) - db.days_since(first_reply[a["app_id"]])
             for a in apps if a["app_id"] in first_reply]
    today = db.today()
    recent = lambda days: sum(1 for a in apps if db.days_since(a["applied_at"]) <= days)
    return {
        "note": "Rates are only meaningful with enough applications; treat any group under 10 as anecdotal.",
        "overall": db.compute_stats(con),
        "pace": {"last_7_days": recent(7), "last_30_days": recent(30), "as_of": today.isoformat()},
        "days_to_first_reply": {"median": statistics.median(waits) if waits else None, "replies_counted": len(waits)},
        "by_source": group(lambda a: a["source"] or "unknown"),
        "by_location": group(lambda a: tiers.get(tier_of.get(a["job_id"]), "not classified")),
        "by_role_kind": group(lambda a: role_kind[titles.level(a["title"])]),
        "by_match_score": group(score_band),
        "by_month": group(lambda a: a["applied_at"][:7]),
    }


def gaps(con, prefs: dict, profile: dict, search: dict) -> dict:
    min_match = prefs.get("min_match_score", 70)
    scored = [dict(r) for r in con.execute(
        "SELECT title, description FROM jobs WHERE match_score >= ? AND description != ''", (min_match,))]
    basis = f"jobs Claude scored {min_match} or higher"
    if len(scored) < 20:  # not enough read-and-scored jobs yet: fall back to the rule-based score
        scored = [dict(r) for r in con.execute(
            "SELECT title, description FROM jobs WHERE COALESCE(match_score, pre_score) >= 70 AND description != ''")]
        basis = "jobs with a match or pre-score of 70 or higher (few jobs have been read and scored so far)"
    resume_path = db.DATA / "resume.txt"
    resume = resume_path.read_text(encoding="utf-8").lower() if resume_path.exists() else ""
    # "keywords" are search terms for pre-scoring, not claims about the user, so they are left out.
    claims = {k: v for k, v in profile.items() if not k.startswith(("keyword", "_", "target_roles"))}
    have = resume + "\n" + json.dumps(claims, ensure_ascii=False).lower()

    rows = []
    for terms in search["vocabulary"]:    # the skills worth counting in this field, from the search profile
        p = pattern(terms)
        n = sum(1 for j in scored if p.search(f"{j['title']}\n{j['description']}".lower()))
        if n:
            rows.append({"skill": terms[0], "jobs": n, "share_pct": rate(n, len(scored)), "on_resume": bool(p.search(have))})
    rows.sort(key=lambda r: -r["jobs"])
    return {
        "basis": basis,
        "jobs_analysed": len(scored),
        "note": "A skill is 'on_resume' if the word appears in the resume or profile. Missing does not mean the "
                "user lacks it: ask before suggesting it be added, and never add a skill they do not have.",
        "asked_for_but_not_on_resume": [r for r in rows if not r["on_resume"]][:25],
        "asked_for_and_on_resume": [r for r in rows if r["on_resume"]][:20],
    }


MIN_GROUP = 15        # decisions needed on each side before feedback says anything
MIN_TERM_JOBS = 5     # a term seen in fewer jobs than this is left out
STOP_WORDS = {"and", "the", "for", "with", "of", "in", "to", "a", "an", "at", "or", "m", "f", "d", "w", "x"}


def _share(n: int, whole: int) -> float:
    return round(100 * n / whole, 1) if whole else 0.0


def feedback(con, search: dict) -> dict:
    """Compare the jobs the user went for with the ones they passed on. Suggestions only."""
    rows = [dict(r) for r in con.execute(
        "SELECT id, title, COALESCE(description, '') AS description, decision, pre_score, match_score FROM jobs "
        "WHERE decision IN ('applied', 'shortlisted', 'approved', 'skipped')")]
    chosen = [r for r in rows if r["decision"] != "skipped"]
    passed = [r for r in rows if r["decision"] == "skipped"]
    out = {
        "chosen": len(chosen), "passed": len(passed),
        "note": "Chosen means applied, approved or shortlisted; passed means skipped. These are observations from "
                "the user's own decisions, not instructions. Change the search profile only after showing the "
                "user a suggestion and getting a yes, then run preview.py to see the effect.",
    }
    if len(chosen) < MIN_GROUP or len(passed) < MIN_GROUP:
        out["enough_data"] = False
        out["why"] = (f"Feedback needs at least {MIN_GROUP} chosen and {MIN_GROUP} passed jobs; "
                      f"there are {len(chosen)} and {len(passed)}. Nothing is suggested yet.")
        return out
    out["enough_data"] = True

    def compare(found) -> tuple[int, int]:
        return sum(1 for r in chosen if found(r)), sum(1 for r in passed if found(r))

    replied = {r["job_id"] for r in con.execute(
        "SELECT DISTINCT a.job_id FROM status_history h JOIN applications a ON a.id = h.application_id "
        f"WHERE h.new_status IN ({','.join('?' * len(db.RESPONDED))})", db.RESPONDED)}
    sent = [r for r in rows if r["decision"] == "applied"]

    keywords = []
    for term, weight in search["keywords"].items():
        p = pattern([term])
        c, s = compare(lambda r: p.search(f"{r['title']}\n{r['description']}".lower()))
        if c + s < MIN_TERM_JOBS:
            continue
        gap = _share(c, len(chosen)) - _share(s, len(passed))
        with_term = [r for r in sent if p.search(f"{r['title']}\n{r['description']}".lower())]
        row = {"keyword": term, "weight": weight, "chosen_jobs": c, "passed_jobs": s,
               "chosen_pct": _share(c, len(chosen)), "passed_pct": _share(s, len(passed)), "gap_pct": round(gap, 1),
               "applied_jobs": len(with_term), "of_those_replied": sum(1 for r in with_term if r["id"] in replied)}
        if gap >= 20 and weight < 10:
            row["suggestion"] = "more common in jobs you went for: consider a higher weight"
        elif gap <= -20:
            row["suggestion"] = "more common in jobs you passed on: consider a lower weight or removing it"
        keywords.append(row)
    keywords.sort(key=lambda r: -abs(r["gap_pct"]))

    words: dict[str, list[int]] = {}
    for side, group in ((0, chosen), (1, passed)):
        for r in group:
            for w in set(re.findall(r"[a-z][a-z0-9+#.]*", r["title"].lower())) - STOP_WORDS:
                words.setdefault(w, [0, 0])[side] += 1
    title_words = []
    for w, (c, s) in words.items():
        if c + s < MIN_TERM_JOBS:
            continue
        gap = _share(c, len(chosen)) - _share(s, len(passed))
        if abs(gap) >= 15:
            title_words.append({
                "word": w, "chosen_jobs": c, "passed_jobs": s, "gap_pct": round(gap, 1),
                "suggestion": "titles with this word are mostly ones you went for" if gap > 0 else
                              "titles with this word are mostly ones you passed on: a candidate exclude term "
                              "if that is always true"})
    title_words.sort(key=lambda r: -abs(r["gap_pct"]))

    both = [r for r in rows if r["pre_score"] is not None and r["match_score"] is not None]
    far = [r for r in both if abs(r["pre_score"] - r["match_score"]) >= 20]
    reasons: dict[str, int] = {}
    for r in con.execute("SELECT skip_reason FROM jobs WHERE decision = 'skipped' AND COALESCE(skip_reason, '') != ''"):
        reasons[r["skip_reason"]] = reasons.get(r["skip_reason"], 0) + 1
    out.update({
        "applied": len(sent), "applied_and_replied": sum(1 for r in sent if r["id"] in replied),
        "keywords": keywords[:25],
        "title_words": title_words[:20],
        "pre_score_against_read_score": {
            "jobs_with_both": len(both),
            "mean_difference": round(statistics.mean(r["pre_score"] - r["match_score"] for r in both), 1) if both else None,
            "differ_by_20_or_more": len(far),
            "meaning": "A positive mean means the rule-based score runs higher than the score after reading "
                       "the description, so min_pre_score could go up; negative means good jobs may be "
                       "falling below it.",
        },
        "common_skip_reasons": sorted(({"reason": k, "jobs": v} for k, v in reasons.items()),
                                      key=lambda r: -r["jobs"])[:10],
    })
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Job search analytics and resume gap report")
    ap.add_argument("report", nargs="?", default="all", choices=["all", "funnel", "gaps", "feedback"])
    args = ap.parse_args()
    try:
        cfg = config.load()
    except config.ConfigError as e:
        print(json.dumps({"error": str(e)}))
        return 1
    prefs, profile, search = cfg.prefs, cfg.profile, cfg.search
    con = db.connect()
    try:
        out = {}
        if args.report in ("all", "funnel"):
            out["funnel"] = funnel(con, prefs, search)
        if args.report in ("all", "gaps"):
            out["gaps"] = gaps(con, prefs, profile, search)
        if args.report in ("all", "feedback"):
            out["feedback"] = feedback(con, search)
    finally:
        con.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
