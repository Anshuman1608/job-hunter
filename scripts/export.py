"""Build the Excel workbook and HTML dashboard from the tracker database.

    uv run python scripts/export.py

Both files are regenerated from scratch on every run; the database is the source of truth.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import db

XLSX_PATH = db.DATA / "Job_Tracker.xlsx"
HTML_PATH = db.DATA / "dashboard.html"
TEMPLATE = Path(__file__).with_name("dashboard_template.html")

STATUS_LABEL = {
    "applied": "Applied", "acknowledged": "Acknowledged", "assessment": "Assessment",
    "interview": "Interview", "offer": "Offer", "accepted": "Accepted", "rejected": "Rejected",
    "withdrawn": "Withdrawn", "ghosted": "No reply (ghosted)", "apply_failed": "Apply failed",
}
STATUS_FILL = {
    "applied": "E8EEF9", "acknowledged": "DCE9FB", "assessment": "FFF1CC", "interview": "FFE2B8",
    "offer": "D3F0D8", "accepted": "B7E4BF", "rejected": "F9D6D6", "withdrawn": "E6E6E6",
    "ghosted": "EDEDED", "apply_failed": "F3D9E6",
}
HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(bold=True, color="FFFFFF")
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(bottom=THIN)


def safe(value):
    """Stop text from job posts or emails being read by Excel as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def day(ts: str | None) -> str:
    return ts[:10] if ts else ""


def minute(ts: str | None) -> str:
    return ts[:16] if ts else ""


def write_table(ws, headers, rows, widths, start_row=1, status_col=None, link_col=None, wrap_cols=()):
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=c, value=h)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    for r, row in enumerate(rows, start_row + 1):
        for c, value in enumerate(row, 1):
            cell = ws.cell(row=r, column=c, value=safe(value))
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=(c - 1) in wrap_cols)
            if link_col is not None and c - 1 == link_col and isinstance(value, str) \
                    and value.startswith(("http://", "https://")):
                cell.hyperlink = value
                cell.font = Font(color="0563C1", underline="single")
        if status_col is not None:
            label = row[status_col]
            key = next((k for k, v in STATUS_LABEL.items() if v == label), None)
            if key:
                ws.cell(row=r, column=status_col + 1).fill = PatternFill("solid", fgColor=STATUS_FILL[key])
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    last = start_row + max(len(rows), 1)
    ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(headers))}{last}"


APP_HEADERS = ["ID", "Applied on", "Company", "Role", "Location", "Status", "Last update", "Match",
               "Source", "Method", "Next action", "Due", "HR contact", "Notes", "Job link"]
APP_WIDTHS = [6, 12, 24, 34, 20, 20, 12, 8, 14, 14, 30, 12, 30, 40, 45]


def app_row(a, contacts_by_company):
    people = contacts_by_company.get((a["company"] or "").lower(), [])
    contact = "; ".join(f"{p['name'] or ''} <{p['email']}>".strip() for p in people)
    return [a["app_id"], day(a["applied_at"]), a["company"], a["title"], a["location"],
            STATUS_LABEL.get(a["status"], a["status"]), day(a["status_updated_at"]), a["match_score"],
            a["source"], a["method"], a["next_action"], day(a["next_action_due"]), contact,
            a["notes"], a["url"]]


def gather(con) -> dict:
    prefs_path = db.ROOT / "config" / "preferences.json"
    prefs = json.loads(prefs_path.read_text(encoding="utf-8")) if prefs_path.exists() else {}
    contacts = [dict(r) for r in con.execute("SELECT * FROM contacts ORDER BY company, name")]
    by_company: dict[str, list] = {}
    for c in contacts:
        by_company.setdefault((c["company"] or "").lower(), []).append(c)
    min_match = prefs.get("min_match_score", 70)
    tier_label = {t["priority"]: t["label"] for t in (prefs.get("locations") or {}).get("tiers", [])}
    stats = db.compute_stats(con)

    # Pipeline: every stage is a subset of the one before it.
    one = lambda sql, *p: con.execute(sql, p).fetchone()[0]
    found = one("SELECT COUNT(*) FROM jobs")
    good = one("SELECT COUNT(*) FROM jobs WHERE decision = 'applied' OR COALESCE(match_score, pre_score) >= ?", min_match)
    pipeline = [
        {"key": "found", "label": "Openings found", "count": found},
        {"key": "good", "label": f"Good match ({min_match}+)", "count": good},
        {"key": "applied", "label": "Applied", "count": stats["total_applied"]},
        {"key": "replied", "label": "Got a reply", "count": stats["responded"]},
        {"key": "interview", "label": "Interview", "count": stats["interviewed"]},
    ]

    days: dict[str, int] = {}
    for r in con.execute("SELECT substr(applied_at, 1, 10) AS d, COUNT(*) AS n FROM applications "
                         "WHERE status != 'apply_failed' GROUP BY d"):
        days[r["d"]] = r["n"]

    by = stats["by_status"]
    groups = [
        {"label": "Waiting for a reply", "count": by.get("applied", 0) + by.get("acknowledged", 0)},
        {"label": "In process", "count": by.get("assessment", 0) + by.get("interview", 0)},
        {"label": "Offer", "count": by.get("offer", 0) + by.get("accepted", 0)},
        {"label": "No reply", "count": by.get("ghosted", 0)},
        {"label": "Rejected", "count": by.get("rejected", 0)},
        {"label": "Withdrawn", "count": by.get("withdrawn", 0)},
    ]

    open_jobs = [dict(r) for r in con.execute(
        "SELECT id, company, title, location, location_tier, source, url, match_score, pre_score, decision, "
        "COALESCE(match_score, pre_score) AS score FROM jobs WHERE decision IN ('new', 'shortlisted') "
        "ORDER BY score DESC, location_tier")]
    bands = [("Below 60", 0, 59), ("60-69", 60, 69), ("70-79", 70, 79), ("80-89", 80, 89), ("90+", 90, 1000)]
    tiers: dict[str, int] = {}
    sources: dict[str, int] = {}
    for j in open_jobs:
        label = tier_label.get(j["location_tier"], "Other")
        tiers[label] = tiers.get(label, 0) + 1
        sources[j["source"] or "unknown"] = sources.get(j["source"] or "unknown", 0) + 1
    openings = {
        "total": len(open_jobs),
        "read": sum(1 for j in open_jobs if j["match_score"] is not None),
        "by_tier": [{"label": lbl, "count": tiers.get(lbl, 0)} for lbl in tier_label.values()],
        "by_band": [{"label": lbl, "count": sum(1 for j in open_jobs if j["score"] is not None and lo <= j["score"] <= hi)}
                    for lbl, lo, hi in bands],
        "by_source": [{"label": s, "count": n} for s, n in sorted(sources.items(), key=lambda kv: -kv[1])],
        # best first, but the user's location priority outranks a few points of score
        "top": [{"id": j["id"], "score": j["score"], "read": j["match_score"] is not None, "company": j["company"],
                 "title": j["title"], "location": j["location"] or "", "url": j["url"] or "",
                 "tier": tier_label.get(j["location_tier"], "")}
                for j in sorted(open_jobs, key=lambda j: (j["location_tier"] or 9, -(j["score"] or 0)))[:10]],
    }

    for item, j in zip(openings["top"], sorted(open_jobs, key=lambda j: (j["location_tier"] or 9, -(j["score"] or 0)))[:10]):
        item["source"] = j["source"] or ""
    due = db.due_items(con, prefs.get("followup_after_days", 7), prefs.get("ghosted_after_days", 30))
    brief = build_brief(con, stats, due, open_jobs, min_match, tier_label, days)

    return {
        "brief": brief,
        "pipeline": pipeline,
        "days": days,
        "groups": groups,
        "openings": openings,
        "apps": db.applications(con),
        "contacts": contacts,
        "contacts_by_company": by_company,
        "emails": [dict(r) for r in con.execute(
            """SELECT e.received_at, e.sender, e.subject, e.category, e.summary, e.saved_path,
                      j.company, j.title, e.application_id
               FROM emails e LEFT JOIN applications a ON a.id = e.application_id
               LEFT JOIN jobs j ON j.id = a.job_id ORDER BY e.received_at DESC""")],
        "interviews": [dict(r) for r in con.execute(
            """SELECT i.scheduled_at, i.round, i.mode, i.link, i.interviewer, i.outcome, j.company, j.title
               FROM interviews i JOIN applications a ON a.id = i.application_id
               JOIN jobs j ON j.id = a.job_id ORDER BY i.scheduled_at DESC""")],
        "skipped": [dict(r) for r in con.execute(
            """SELECT first_seen, company, title, location, match_score, decision, skip_reason, source, url
               FROM jobs WHERE decision != 'applied' ORDER BY first_seen DESC""")],
        "stats": stats,
        "due": due,
    }


def nice_date(ts: str) -> str:
    d = dt.datetime.strptime(ts[:10], "%Y-%m-%d")
    return f"{d.day} {d:%b}"


def build_brief(con, stats, due, open_jobs, min_match, tier_label, days) -> dict:
    """The summary line, headline numbers and prioritised next steps shown at the top of the dashboard."""
    today = db.today()
    ago = lambda n: (today - dt.timedelta(days=n)).isoformat()
    in_range = lambda lo, hi: sum(n for d, n in days.items() if lo < d <= hi)
    last7, prev7 = in_range(ago(7), today.isoformat()), in_range(ago(14), ago(7))

    waiting = db.applications(con, f"a.status IN ({','.join('?' * len(db.WAITING))})", db.WAITING)
    oldest = max((db.days_since(a["status_updated_at"]) or 0 for a in waiting), default=0)
    good = [j for j in open_jobs if (j["score"] or 0) >= min_match]
    good_read = [j for j in good if j["match_score"] is not None]
    unread = [j for j in open_jobs if j["match_score"] is None]
    top_tier = min(tier_label) if tier_label else None
    good_top_tier = sum(1 for j in good if j["location_tier"] == top_tier)
    interviews = due["upcoming_interviews"]
    total = stats["total_applied"]

    # ---- weekly series, Monday-start, last 12 weeks
    monday = today - dt.timedelta(days=today.weekday())
    weeks = []
    for w in range(11, -1, -1):
        start = monday - dt.timedelta(weeks=w)
        end = start + dt.timedelta(days=6)
        count = sum(n for d, n in days.items() if start.isoformat() <= d <= end.isoformat())
        weeks.append({"label": f"{start.day} {start:%b}", "count": count,
                      "range": f"{start.day} {start:%b} to {end.day} {end:%b}"})

    # ---- headline numbers
    kpis = [
        {"label": "Applications sent", "value": total,
         "note": f"{last7} in the last 7 days, {prev7} the week before"},
        {"label": "Waiting for a reply", "value": stats["awaiting_reply"],
         "note": f"longest wait {oldest} days" if waiting else "nothing outstanding"},
        {"label": "Reply rate", "value": f"{stats['response_rate_pct']:g}%",
         "note": f"{stats['responded']} of {total} answered" + ("; too few to judge yet" if total < 10 else "")},
        {"label": "Interviews", "value": stats["interviewed"],
         "note": (f"next on {nice_date(interviews[0]['scheduled_at'])}, {interviews[0]['company']}"
                  if interviews else "none scheduled")},
        {"label": "Offers", "value": stats["offers"], "note": "received so far"},
        {"label": "Ready to apply", "value": len(good),
         "note": f"good matches; {good_top_tier} in {tier_label.get(top_tier, 'top tier')}" if good
                 else "no good matches waiting"},
    ]

    # ---- next steps, most urgent first
    job_link = lambda j: {"text": f"{j['company']}: {j['title']}", "url": j["url"] or ""}
    app_link = lambda a: {"text": f"{a['company']}: {a['title']}", "url": a.get("url") or ""}
    steps = []
    if interviews:
        steps.append({"kind": "Prepare", "title": f"Prepare for {len(interviews)} upcoming interview{'s' * (len(interviews) > 1)}",
                      "detail": "; ".join(f"{i['company']} on {nice_date(i['scheduled_at'])} at {i['scheduled_at'][11:16]}"
                                          for i in interviews[:3]) + ". Run /job-hunt prep <company> for notes.",
                      "links": []})
    overdue = [a for a in due["next_actions"] if a["overdue"]]
    pending = [a for a in due["next_actions"] if not a["overdue"]]
    if overdue:
        steps.append({"kind": "Overdue", "title": f"{len(overdue)} task{'s' * (len(overdue) > 1)} past the due date",
                      "detail": "; ".join(f"{a['company']}: {a['next_action']}" for a in overdue[:3]) + ".",
                      "links": []})
    if pending:
        steps.append({"kind": "To do", "title": f"{len(pending)} task{'s' * (len(pending) > 1)} due soon",
                      "detail": "; ".join(f"{a['company']}: {a['next_action']} (by {nice_date(a['next_action_due'])})"
                                          if a["next_action_due"] else f"{a['company']}: {a['next_action']}"
                                          for a in pending[:3]) + ".", "links": []})
    if good_read:
        best = sorted(good_read, key=lambda j: (j["location_tier"] or 9, -j["score"]))[:3]
        steps.append({"kind": "Apply", "title": f"Apply to {len(good_read)} opening{'s' * (len(good_read) > 1)} already read and scored {min_match} or higher",
                      "detail": "Start with these. Run /job-hunt to apply with your approval.",
                      "links": [job_link(j) for j in best]})
    if unread:
        strong = sum(1 for j in unread if (j["pre_score"] or 0) >= min_match)
        steps.append({"kind": "Review", "title": f"Review {len(unread)} opening{'s' * (len(unread) > 1)} not read yet",
                      "detail": f"{strong} look strong on a first estimate. Run /job-hunt search to have them read and scored.",
                      "links": []})
    if due["followups_due"]:
        f = due["followups_due"]
        steps.append({"kind": "Follow up", "title": f"Follow up on {len(f)} application{'s' * (len(f) > 1)} with no reply",
                      "detail": "Silent for a week or more. Run /job-hunt followup for drafts.",
                      "links": [app_link(a) for a in f[:3]]})
    if due["ghost_candidates"]:
        g = due["ghost_candidates"]
        steps.append({"kind": "Close out", "title": f"{len(g)} application{'s' * (len(g) > 1)} silent for a month or more",
                      "detail": "These will be marked as no reply on the next run.", "links": []})
    if total and not last7:
        steps.append({"kind": "Pace", "title": "No applications sent in the last 7 days",
                      "detail": "Run /job-hunt to pick up the search.", "links": []})
    if not steps:
        steps.append({"kind": "Start", "title": "Find openings", "detail": "Run /job-hunt search.", "links": []})

    # ---- one-sentence summary
    parts = [f"{total} application{'s' * (total != 1)} sent"]
    parts.append(f"{stats['responded']} answered" if stats["responded"] else "none answered yet" if total else "")
    if interviews:
        parts.append(f"next interview on {nice_date(interviews[0]['scheduled_at'])} with {interviews[0]['company']}")
    tail = (f"{len(good)} good-match openings are ready to apply to, {good_top_tier} of them in "
            f"{tier_label.get(top_tier, 'your top location tier')}." if good else "No good-match openings are waiting.")
    headline = ", ".join(p for p in parts if p) + ". " + tail
    return {"headline": headline, "kpis": kpis, "steps": steps[:6], "weeks": weeks}


def action_rows(due) -> list[list]:
    rows = []
    for i in due["upcoming_interviews"]:
        rows.append(["Interview", minute(i["scheduled_at"]), i["company"], i["title"],
                     ", ".join(x for x in (i["round"], i["mode"], i["interviewer"]) if x), i["link"]])
    for a in due["next_actions"]:
        rows.append(["Overdue" if a["overdue"] else "To do", day(a["next_action_due"]), a["company"], a["title"],
                     a["next_action"], a["url"]])
    for a in due["followups_due"]:
        rows.append(["Follow up", "", a["company"], a["title"],
                     f"No reply for {a['days_idle']} days since {STATUS_LABEL[a['status']].lower()}", a["url"]])
    for a in due["ghost_candidates"]:
        rows.append(["Likely ghosted", "", a["company"], a["title"],
                     f"No reply for {a['days_idle']} days", a["url"]])
    return rows


def build_xlsx(d: dict) -> Path:
    wb = Workbook()
    stats = d["stats"]

    # ---- Dashboard
    ws = wb.active
    ws.title = "Dashboard"
    ws["A1"] = "Job Application Tracker"
    ws["A1"].font = Font(bold=True, size=18, color="1F3864")
    ws["A2"] = f"Updated {db.now()[:16]}"
    ws["A2"].font = Font(color="7F7F7F")
    tiles = [("Applications", stats["total_applied"]), ("Awaiting reply", stats["awaiting_reply"]),
             ("Got a response", stats["responded"]), ("Response rate", f"{stats['response_rate_pct']}%"),
             ("Reached interview", stats["interviewed"]), ("Interview rate", f"{stats['interview_rate_pct']}%"),
             ("Offers", stats["offers"]), ("Failed attempts", stats["apply_failed"])]
    for i, (label, value) in enumerate(tiles):
        r = 4 + i
        ws.cell(row=r, column=1, value=label)
        cell = ws.cell(row=r, column=2, value=value)
        cell.font = Font(bold=True, size=12)
        cell.alignment = Alignment(horizontal="right")

    def small_table(top, col, title, headers, rows):
        ws.cell(row=top, column=col, value=title).font = Font(bold=True, size=12, color="1F3864")
        for c, h in enumerate(headers):
            cell = ws.cell(row=top + 1, column=col + c, value=h)
            cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        for r, row in enumerate(rows, top + 2):
            for c, v in enumerate(row):
                ws.cell(row=r, column=col + c, value=safe(v)).border = BORDER
        return top + 2, top + 1 + len(rows)

    months = list(stats["by_month"].items())
    first, last = small_table(4, 4, "Applications per month", ["Month", "Applications"], months)
    small_table(4, 7, "By current status", ["Status", "Count"],
                [(STATUS_LABEL[s], n) for s, n in stats["by_status"].items()])
    small_table(4, 10, "By source", ["Source", "Applied", "Responded"],
                [(s, v["applied"], v["responded"]) for s, v in stats["by_source"].items()])
    if months:
        chart = BarChart()
        chart.type, chart.style = "col", 10
        chart.title, chart.legend = "Applications per month", None
        chart.y_axis.title, chart.y_axis.majorGridlines = "Applications", None
        chart.add_data(Reference(ws, min_col=5, min_row=first - 1, max_row=last), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=4, min_row=first, max_row=last))
        chart.height, chart.width = 7.5, 16
        ws.add_chart(chart, f"A{max(14, last + 3)}")
    for col, w in zip("ABCDEFGHIJKL", [22, 14, 3, 12, 14, 3, 22, 8, 3, 16, 10, 12]):
        ws.column_dimensions[col].width = w

    # ---- Action Needed
    ws = wb.create_sheet("Action Needed")
    write_table(ws, ["Type", "When", "Company", "Role", "What", "Link"], action_rows(d["due"]),
                [16, 18, 24, 34, 50, 45], link_col=5, wrap_cols=(4,))

    # ---- All Applications
    ws = wb.create_sheet("All Applications")
    write_table(ws, APP_HEADERS, [app_row(a, d["contacts_by_company"]) for a in d["apps"]], APP_WIDTHS,
                status_col=5, link_col=14, wrap_cols=(10, 13))

    # ---- One sheet per month, newest first
    by_month: dict[str, list] = {}
    for a in d["apps"]:
        by_month.setdefault(a["applied_at"][:7], []).append(a)
    for month in sorted(by_month, reverse=True):
        apps = by_month[month]
        ws = wb.create_sheet(month)
        name = dt.datetime.strptime(month, "%Y-%m").strftime("%B %Y")
        ok = [a for a in apps if a["status"] != "apply_failed"]
        count = lambda *st: sum(1 for a in ok if a["status"] in st)
        ws["A1"] = name
        ws["A1"].font = Font(bold=True, size=14, color="1F3864")
        ws["A2"] = (f"Applied: {len(ok)}   |   Awaiting reply: {count(*db.WAITING)}   |   "
                    f"In process: {count('assessment', 'interview')}   |   Offers: {count('offer', 'accepted')}   |   "
                    f"Rejected: {count('rejected')}   |   No reply: {count('ghosted')}")
        write_table(ws, APP_HEADERS, [app_row(a, d["contacts_by_company"]) for a in apps], APP_WIDTHS,
                    start_row=4, status_col=5, link_col=14, wrap_cols=(10, 13))

    # ---- HR Contacts
    ws = wb.create_sheet("HR Contacts")
    write_table(ws, ["Name", "Email", "Phone", "Company", "Role", "First seen", "Last contact", "Notes"],
                [[c["name"], c["email"], c["phone"], c["company"], c["role"], day(c["first_seen"]),
                  day(c["last_contact"]), c["notes"]] for c in d["contacts"]],
                [24, 34, 16, 24, 18, 12, 12, 40], wrap_cols=(7,))

    # ---- Email Log
    ws = wb.create_sheet("Email Log")
    write_table(ws, ["Received", "From", "Subject", "Category", "Summary", "Company", "Role", "Saved file"],
                [[minute(e["received_at"]), e["sender"], e["subject"], (e["category"] or "").replace("_", " "),
                  e["summary"], e["company"], e["title"], e["saved_path"]] for e in d["emails"]],
                [17, 32, 44, 18, 60, 22, 30, 40], wrap_cols=(4,))

    # ---- Interviews
    ws = wb.create_sheet("Interviews")
    write_table(ws, ["When", "Company", "Role", "Round", "Mode", "Interviewer", "Outcome", "Link"],
                [[minute(i["scheduled_at"]), i["company"], i["title"], i["round"], i["mode"], i["interviewer"],
                  i["outcome"], i["link"]] for i in d["interviews"]],
                [17, 24, 34, 18, 14, 24, 24, 45], link_col=7)

    # ---- Jobs not applied to
    ws = wb.create_sheet("Not Applied")
    write_table(ws, ["First seen", "Company", "Role", "Location", "Match", "Decision", "Reason", "Source", "Job link"],
                [[day(j["first_seen"]), j["company"], j["title"], j["location"], j["match_score"], j["decision"],
                  j["skip_reason"], j["source"], j["url"]] for j in d["skipped"]],
                [12, 24, 34, 20, 8, 12, 40, 14, 45], link_col=8, wrap_cols=(6,))

    target = XLSX_PATH
    try:
        wb.save(target)
    except PermissionError:  # workbook is open in Excel
        target = XLSX_PATH.with_name(f"Job_Tracker_{dt.datetime.now():%Y%m%d-%H%M%S}.xlsx")
        wb.save(target)
    return target


def build_html(d: dict) -> Path:
    stats = d["stats"]
    payload = {
        "updated": db.now()[:16],
        "today": db.today().isoformat(),
        "todayLabel": f"{db.today().day} {db.today():%B %Y}",
        "brief": d["brief"],
        "pipeline": d["pipeline"],
        "days": d["days"],
        "groups": d["groups"],
        "openings": d["openings"],
        "sources": [{"label": s, **v} for s, v in stats["by_source"].items()],
        "contacts": [{"name": c["name"] or "", "email": c["email"], "company": c["company"] or "",
                      "role": c["role"] or "", "last": day(c["last_contact"])} for c in d["contacts"][:12]],
        "emails": [{"when": minute(e["received_at"]), "sender": e["sender"] or "", "subject": e["subject"] or "",
                    "category": (e["category"] or "").replace("_", " "), "summary": e["summary"] or "",
                    "company": e["company"] or ""} for e in d["emails"][:10]],
        "stats": stats,
        "months": [{"key": m, "label": dt.datetime.strptime(m, "%Y-%m").strftime("%b %Y"), "count": n}
                   for m, n in stats["by_month"].items()],
        "statuses": [{"key": s, "label": STATUS_LABEL[s], "count": n} for s, n in stats["by_status"].items()],
        "actions": [dict(zip(("type", "when", "company", "role", "what", "link"), r)) for r in action_rows(d["due"])],
        "apps": [{
            "id": a["app_id"], "applied": day(a["applied_at"]), "company": a["company"], "role": a["title"],
            "location": a["location"] or "", "status": a["status"], "statusLabel": STATUS_LABEL.get(a["status"], a["status"]),
            "updated": day(a["status_updated_at"]), "score": a["match_score"], "source": a["source"] or "",
            "next": a["next_action"] or "", "url": a["url"] or "",
        } for a in d["apps"]],
    }
    # "</" must not appear inside the script block; job and email text is untrusted.
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    HTML_PATH.write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", blob), encoding="utf-8")
    return HTML_PATH


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    con = db.connect()
    try:
        d = gather(con)
    finally:
        con.close()
    result = {"workbook": str(build_xlsx(d)), "dashboard": str(build_html(d)),
              "applications": len(d["apps"])}
    if result["workbook"] != str(XLSX_PATH):
        result["warning"] = "Job_Tracker.xlsx is open in Excel, so a timestamped copy was written instead."
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
