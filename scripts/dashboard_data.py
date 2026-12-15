"""Everything the HTML dashboard shows, as one JSON-ready dict.

The dashboard is a static file: it can display and filter this data, but it cannot change
the tracker. Buttons that "do" something copy a /job-hunt command for Claude Code instead.
"""
from __future__ import annotations

import datetime as dt
import json

import db

STATUS_LABEL = {
    "applied": "Applied", "acknowledged": "Acknowledged", "assessment": "Assessment",
    "interview": "Interview", "offer": "Offer", "accepted": "Accepted", "rejected": "Rejected",
    "withdrawn": "Withdrawn", "ghosted": "No reply", "apply_failed": "Apply failed",
}
EMAIL_LABEL = {
    "acknowledgement": "Acknowledgement", "assessment": "Assessment", "interview": "Interview",
    "needs_reply": "Needs reply", "rejection": "Rejection", "offer": "Offer",
    "recruiter_outreach": "Recruiter", "other": "Other",
}
PROGRESSED = ("acknowledged",) + db.RESPONDED   # the employer reacted in some way


def day(ts):
    return ts[:10] if ts else ""


def minute(ts):
    return ts[:16] if ts else ""


def nice(ts) -> str:
    d = dt.datetime.strptime(ts[:10], "%Y-%m-%d")
    return f"{d.day} {d:%b}"


def build_payload(con, prefs: dict, profile: dict, stats: dict, due: dict, search: dict | None = None) -> dict:
    today = db.today()
    min_match = prefs.get("min_match_score", 70)
    tiers = sorted((prefs.get("locations") or {}).get("tiers", []), key=lambda t: t["priority"])
    tier_label = {t["priority"]: t["label"] for t in tiers}

    name = (profile.get("name") or "").strip()
    meta_row = lambda k: (con.execute("SELECT value FROM meta WHERE key = ?", (k,)).fetchone() or [None])[0]

    # ---------------------------------------------------------- applications
    history: dict[int, list] = {}
    for r in con.execute("SELECT application_id, old_status, new_status, changed_at, reason FROM status_history ORDER BY id"):
        history.setdefault(r["application_id"], []).append(
            {"to": r["new_status"], "label": STATUS_LABEL.get(r["new_status"], r["new_status"]),
             "at": minute(r["changed_at"]), "reason": r["reason"] or ""})
    interviews: dict[int, list] = {}
    for r in con.execute("SELECT * FROM interviews ORDER BY scheduled_at"):
        interviews.setdefault(r["application_id"], []).append(
            {"round": r["round"] or "", "at": minute(r["scheduled_at"]), "mode": r["mode"] or "",
             "link": r["link"] or "", "interviewer": r["interviewer"] or "", "outcome": r["outcome"] or ""})
    job_tier = {r["id"]: r["location_tier"] for r in con.execute("SELECT id, location_tier FROM jobs")}

    apps = []
    for a in db.applications(con):
        reached = {h["to"] for h in history.get(a["app_id"], [])} | {a["status"]}
        apps.append({
            "id": a["app_id"], "jobId": a["job_id"], "company": a["company"], "role": a["title"],
            "location": a["location"] or "", "tier": tier_label.get(job_tier.get(a["job_id"]), ""),
            "applied": day(a["applied_at"]), "status": a["status"],
            "statusLabel": STATUS_LABEL.get(a["status"], a["status"]), "updated": day(a["status_updated_at"]),
            "idle": db.days_since(a["status_updated_at"]), "score": a["match_score"],
            "matchNotes": a["match_notes"] or "", "source": a["source"] or "", "method": a["method"] or "",
            "next": a["next_action"] or "", "nextDue": day(a["next_action_due"]), "url": a["url"] or "",
            "notes": a["notes"] or "", "salary": a["salary"] or "",
            "progressed": bool(reached & set(PROGRESSED)), "replied": bool(reached & set(db.RESPONDED)),
            "interviewed": bool(reached & set(db.REACHED_INTERVIEW)), "offered": bool(reached & set(db.REACHED_OFFER)),
            "history": history.get(a["app_id"], []), "interviews": interviews.get(a["app_id"], []),
        })
    live = [a for a in apps if a["status"] != "apply_failed"]
    app_by_company: dict[str, list] = {}
    for a in apps:
        app_by_company.setdefault(a["company"].lower(), []).append({"id": a["id"], "role": a["role"]})

    # ---------------------------------------------------------- jobs
    jobs = []
    for r in con.execute(
            "SELECT id, company, title, location, remote, url, source, posted_date, salary, match_score, pre_score, "
            "match_notes, decision, skip_reason, first_seen, location_tier, eligibility, eligibility_reason, "
            "closed_at, repost_of, changed_since_scored FROM jobs WHERE decision != 'applied'"):
        score = r["match_score"] if r["match_score"] is not None else r["pre_score"]
        text = (r["location"] or "").lower()
        arrangement = "Hybrid" if "hybrid" in text else "Remote" if r["remote"] or "remote" in text else "On-site"
        jobs.append({
            "id": r["id"], "company": r["company"], "title": r["title"], "location": r["location"] or "",
            "tier": r["location_tier"] or 9, "tierLabel": tier_label.get(r["location_tier"], "Other"),
            "arrangement": arrangement, "source": r["source"] or "", "url": r["url"] or "",
            "score": score, "evaluated": r["match_score"] is not None, "notes": r["match_notes"] or "",
            "decision": r["decision"], "skipReason": r["skip_reason"] or "", "found": day(r["first_seen"]),
            "posted": r["posted_date"] or "", "salary": r["salary"] or "",
            "eligibility": r["eligibility"] or "eligible", "eligibilityReason": r["eligibility_reason"] or "",
            "closed": day(r["closed_at"]) or "", "changed": bool(r["changed_since_scored"]),
            "reposted": bool(r["repost_of"]) or "reposted" in (r["match_notes"] or ""),
        })
    open_jobs = [j for j in jobs if j["decision"] in ("new", "shortlisted", "approved") and not j["closed"]]
    by_pref = lambda j: (j["tier"], -(j["score"] or 0))
    ready = sorted([j for j in open_jobs if j["evaluated"] and (j["score"] or 0) >= min_match], key=by_pref)
    unread = sorted([j for j in open_jobs if not j["evaluated"]], key=by_pref)
    good_open = [j for j in open_jobs if (j["score"] or 0) >= min_match]

    # ---------------------------------------------------------- emails, contacts
    emails = [{
        "id": r["id"], "when": minute(r["received_at"]), "sender": r["sender"] or "", "subject": r["subject"] or "",
        "category": r["category"] or "other", "categoryLabel": EMAIL_LABEL.get(r["category"], "Other"),
        "summary": r["summary"] or "", "company": r["company"] or "", "role": r["title"] or "",
        "appId": r["application_id"],
    } for r in con.execute(
        """SELECT e.id, e.received_at, e.sender, e.subject, e.category, e.summary, e.application_id,
                  j.company, j.title FROM emails e LEFT JOIN applications a ON a.id = e.application_id
           LEFT JOIN jobs j ON j.id = a.job_id ORDER BY e.received_at DESC""")]
    contacts = [{
        "name": r["name"] or "", "email": r["email"], "phone": r["phone"] or "", "company": r["company"] or "",
        "role": r["role"] or "", "last": day(r["last_contact"]), "notes": r["notes"] or "",
        "apps": app_by_company.get((r["company"] or "").lower(), []),
    } for r in con.execute("SELECT * FROM contacts ORDER BY COALESCE(last_contact, first_seen) DESC")]

    # ---------------------------------------------------------- pipeline (each stage is a subset of the one before)
    found = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    shortlisted = con.execute("SELECT COUNT(*) FROM jobs WHERE decision IN ('shortlisted', 'approved', 'applied')").fetchone()[0]
    pipeline = [
        {"label": "Discovered", "count": found, "hint": "openings the search has stored"},
        {"label": "Shortlisted", "count": shortlisted, "hint": "picked to apply to, including those applied"},
        {"label": "Applied", "count": len(live), "hint": "applications sent"},
        {"label": "Acknowledged", "count": sum(a["progressed"] for a in live), "hint": "employer responded in any way"},
        {"label": "Interview", "count": sum(a["interviewed"] for a in live), "hint": "reached an interview"},
        {"label": "Offer", "count": sum(a["offered"] for a in live), "hint": "received an offer"},
    ]

    # ---------------------------------------------------------- action center
    def app_item(a, reason, when="", urgency="", command=None):
        return {"kind": "app", "id": a["app_id"], "company": a["company"], "title": a["title"], "reason": reason,
                "when": when, "urgency": urgency, "score": None, "estimate": False, "url": a.get("url") or "",
                "command": command}

    def job_item(j, reason, command):
        return {"kind": "job", "id": j["id"], "company": j["company"], "title": j["title"], "reason": reason,
                "when": f"Found {nice(j['found'])}" if j["found"] else "", "urgency": "", "score": j["score"],
                "estimate": not j["evaluated"], "url": j["url"], "command": command}

    overdue = [app_item(a, a["next_action"], f"Due {nice(a['next_action_due'])}", "overdue")
               for a in due["next_actions"] if a["overdue"]]
    overdue += [app_item(a, f"No reply for {a['days_idle']} days since you {'applied' if a['status'] == 'applied' else 'were acknowledged'}",
                         f"Applied {nice(a['applied_at'])}", "due", "/job-hunt followup")
                for a in due["followups_due"]]
    attention = [app_item({"app_id": i["app_id"], "company": i["company"], "title": i["title"]},
                          " ".join(x for x in (i["round"] or "Interview", "with " + i["interviewer"] if i["interviewer"] else "",
                                               "by " + i["mode"] if i["mode"] else "") if x),
                          f"{nice(i['scheduled_at'])} at {i['scheduled_at'][11:16]}", "interview",
                          f"/job-hunt prep {i['company']}")
                 for i in due["upcoming_interviews"]]
    attention += [app_item(a, a["next_action"], f"Due {nice(a['next_action_due'])}" if a["next_action_due"] else "", "todo")
                  for a in due["next_actions"] if not a["overdue"]]
    attention += [app_item(a, f"Silent for {a['days_idle']} days; will be marked as no reply on the next run",
                           f"Applied {nice(a['applied_at'])}", "stale")
                  for a in due["ghost_candidates"]]
    actions = [
        {"key": "overdue", "label": "Overdue follow-ups", "total": len(overdue), "items": overdue[:4],
         "empty": "No follow-ups are overdue."},
        {"key": "attention", "label": "Applications requiring attention", "total": len(attention), "items": attention[:4],
         "empty": "No interviews, deadlines or stale applications right now."},
        {"key": "apply", "label": "High-match jobs ready to apply", "total": len(ready),
         "items": [job_item(j, f"Read in full and scored {j['score']}" + (f". {j['notes']}" if j["notes"] else ""),
                            f"/job-hunt apply {j['id']}") for j in ready[:4]],
         "empty": f"No fully reviewed job scores {min_match} or higher yet."},
        {"key": "review", "label": "Unreviewed job opportunities", "total": len(unread),
         "items": [job_item(j, "Estimated from the title and keywords; not read in full yet", "/job-hunt search")
                   for j in unread[:4]],
         "empty": "Every stored opening has been reviewed."},
    ]

    # ---------------------------------------------------------- headline numbers (only real comparisons)
    counts_by_day: dict[str, int] = {}
    for a in live:
        counts_by_day[a["applied"]] = counts_by_day.get(a["applied"], 0) + 1
    ago = lambda n: (today - dt.timedelta(days=n)).isoformat()
    span = lambda lo, hi: sum(n for d, n in counts_by_day.items() if lo < d <= hi)
    last7, prev7 = span(ago(7), today.isoformat()), span(ago(14), ago(7))
    waiting = [a for a in live if a["status"] in db.WAITING]
    oldest = max((a["idle"] or 0 for a in waiting), default=0)
    nxt = due["upcoming_interviews"][0] if due["upcoming_interviews"] else None
    total = len(live)
    replied = sum(a["replied"] for a in live)
    top_tier = tiers[0]["label"] if tiers else "top location"
    kpis = [
        {"key": "sent", "label": "Total applications", "value": total, "icon": "send",
         "note": f"{last7} in the last 7 days", "trend": last7 - prev7 if (last7 or prev7) else None,
         "trendLabel": "vs the 7 days before"},
        {"key": "waiting", "label": "Awaiting response", "value": len(waiting), "icon": "clock",
         "note": f"Longest wait {oldest} days" if waiting else "Nothing outstanding"},
        {"key": "rate", "label": "Response rate", "value": f"{round(100 * replied / total) if total else 0}%", "icon": "reply",
         "note": f"{replied} of {total} answered" + (" (too few to judge)" if total < 10 else "")},
        {"key": "interviews", "label": "Interviews", "value": sum(a["interviewed"] for a in live), "icon": "calendar",
         "note": f"Next {nice(nxt['scheduled_at'])}, {nxt['company']}" if nxt else "None scheduled"},
        {"key": "offers", "label": "Offers", "value": sum(a["offered"] for a in live), "icon": "award",
         "note": "Received so far"},
        {"key": "ready", "label": "Jobs ready to apply", "value": len(good_open), "icon": "target",
         "note": f"{sum(1 for j in good_open if j['tier'] == 1)} in {top_tier}" if good_open else "No good matches waiting"},
    ]

    runs = [dict(r) for r in con.execute(
        "SELECT started_at, finished_at, jobs_found, jobs_applied, emails_processed FROM runs ORDER BY id DESC LIMIT 5")]
    search = search or {}
    titles = search.get("titles") or {}
    labels = titles.get("labels") or {}
    keywords = sorted((search.get("keywords") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
    sources = [dict(r) for r in con.execute(
        "SELECT board, source, last_fetch_at, last_count, last_kept, complete, error FROM source_state ORDER BY board")]
    partial = [s["board"] for s in sources if not s["complete"]]
    search_profile = {
        labels.get("strong", "Target titles"): ", ".join(titles.get("strong", [])),
        labels.get("related", "Adjacent titles"): ", ".join(titles.get("related", [])),
        labels.get("base", "General titles"): ", ".join(titles.get("base", [])),
        "Titles never shown": ", ".join(titles.get("exclude", [])),
        "Skills looked for (most important first)": ", ".join(k for k, _ in keywords[:25]),
        "Lowest estimated score kept": search.get("min_pre_score"),
        "Unmatched titles kept for review": "When the description fits" if search.get("review_min_weight") else "No",
    } if titles else {}
    source_facts = {
        "Company boards and job boards read": len(sources),
        "Read in full last time": len(sources) - len(partial),
        "Read only in part or failed": ", ".join(partial[:12]) + (" and more" if len(partial) > 12 else ""),
        "Postings marked closed": con.execute("SELECT COUNT(*) FROM jobs WHERE closed_at IS NOT NULL").fetchone()[0],
    } if sources else {}
    last_found = con.execute("SELECT MAX(first_seen) FROM jobs").fetchone()[0]
    return {
        "meta": {
            "generated": db.now()[:16], "today": today.isoformat(),
            "user": {"name": name, "first": name.split(" ")[0] if name else "",
                     "initials": "".join(p[0] for p in name.split()[:2]).upper() if name else "?",
                     "headline": profile.get("headline") or ""},
            "lastEmailSync": minute(meta_row("last_gmail_sync")), "lastSearch": minute(last_found),
            "minMatch": min_match,
            "followDays": prefs.get("followup_after_days", 7), "ghostDays": prefs.get("ghosted_after_days", 30),
        },
        "kpis": kpis, "actions": actions, "pipeline": pipeline,
        "apps": apps, "jobs": jobs, "emails": emails, "contacts": contacts,
        "statusLabels": STATUS_LABEL, "emailLabels": EMAIL_LABEL,
        "tiers": [t["label"] for t in tiers],
        "settings": {
            "Apply mode": "Ask before every submission" if prefs.get("apply_mode") == "approve_first" else str(prefs.get("apply_mode")),
            "Minimum match score to shortlist": min_match,
            "Most applications per run": prefs.get("max_applications_per_run"),
            "Follow up after": f"{prefs.get('followup_after_days', 7)} days without a reply",
            "Mark as no reply after": f"{prefs.get('ghosted_after_days', 30)} days",
            "Location priority": " > ".join(t["label"] for t in tiers),
            "Assisted sites (you click submit)": ", ".join(k for k, v in (prefs.get("sites") or {}).items() if v == "assisted") or "None",
            "Blocked companies": len(prefs.get("company_blocklist", [])),
        },
        "runs": runs,
        "searchProfile": search_profile,
        "sources": source_facts,
    }
