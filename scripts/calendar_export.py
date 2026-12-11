"""Write calendar files for interviews and dated next actions. No calendar account is touched.

    uv run python scripts/calendar_export.py            # writes into data/calendar/

One .ics file per upcoming interview, and one followups.ics holding every dated next action.
Open a file to add it to any calendar app. Times are written as local "floating" times, the
way they were entered, so they show at the same clock time in the user's calendar.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys

import db

INTERVIEW_MINUTES = 60


def _escape(text) -> str:
    return (str(text or "").replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,")
            .replace("\r\n", r"\n").replace("\n", r"\n"))


def _fold(line: str) -> str:
    """Lines longer than 75 bytes are continued on the next line with a leading space (RFC 5545)."""
    out, current = [], ""
    for ch in line:
        if len((current + ch).encode("utf-8")) > 73:
            out.append(current)
            current = " " + ch
        else:
            current += ch
    return "\r\n".join(out + [current])


def _stamp(value: dt.datetime) -> str:
    return value.strftime("%Y%m%dT%H%M%S")


def _when(text: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(db.parse_when(text), "%Y-%m-%d %H:%M:%S") if text else None
    except ValueError:
        return None


def event(uid: str, start: dt.datetime, summary: str, description: str = "", location: str = "",
          minutes: int | None = None, all_day: bool = False, alarm_minutes: int | None = None) -> list[str]:
    lines = ["BEGIN:VEVENT", f"UID:{uid}@job-hunter", f"DTSTAMP:{_stamp(dt.datetime.now())}"]
    if all_day:
        lines += [f"DTSTART;VALUE=DATE:{start:%Y%m%d}", f"DTEND;VALUE=DATE:{start + dt.timedelta(days=1):%Y%m%d}"]
    else:
        lines += [f"DTSTART:{_stamp(start)}", f"DTEND:{_stamp(start + dt.timedelta(minutes=minutes or INTERVIEW_MINUTES))}"]
    lines.append(f"SUMMARY:{_escape(summary)}")
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    if location:
        lines.append(f"LOCATION:{_escape(location)}")
    if alarm_minutes:
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_escape(summary)}",
                  f"TRIGGER:-PT{alarm_minutes}M", "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def calendar(events: list[list[str]]) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//job-hunter//EN", "CALSCALE:GREGORIAN"]
    for e in events:
        lines += e
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def export(con) -> dict:
    folder = db.DATA / "calendar"
    folder.mkdir(parents=True, exist_ok=True)
    due = db.due_items(con)
    written, skipped = [], []
    for i in due["upcoming_interviews"]:
        start = _when(i["scheduled_at"])
        if not start:
            skipped.append({"interview_id": i["interview_id"], "why": "no usable date"})
            continue
        has_time = (start.hour, start.minute) != (0, 0)
        details = "\n".join(x for x in (
            f"{i['title']} at {i['company']}", i["round"] and f"Round: {i['round']}",
            i["interviewer"] and f"With: {i['interviewer']}", i["mode"] and f"How: {i['mode']}",
            i["link"] and f"Link: {i['link']}", f"Prep note: /job-hunt prep {i['company']}") if x)
        slug = re.sub(r"[^a-z0-9]+", "-", i["company"].lower()).strip("-")[:30]
        path = folder / f"interview-{i['interview_id']}-{slug}.ics"
        path.write_text(calendar([event(
            f"interview-{i['interview_id']}", start, f"Interview: {i['company']} ({i['round'] or i['title']})",
            details, i["link"] or i["mode"] or "", all_day=not has_time, alarm_minutes=60 if has_time else None)]),
            encoding="utf-8", newline="")
        written.append(str(path))
    actions = []
    for a in due["next_actions"]:
        when = _when(a["next_action_due"])
        if when:
            actions.append(event(f"action-{a['app_id']}", when, f"{a['next_action']}: {a['company']}",
                                 f"{a['title']} at {a['company']}\nStatus: {a['status']}", all_day=True))
    path = folder / "followups.ics"
    if actions:
        path.write_text(calendar(actions), encoding="utf-8", newline="")
        written.append(str(path))
    elif path.exists():
        path.unlink()
    for old in folder.glob("interview-*.ics"):          # an interview that is past or has an outcome
        if str(old) not in written:
            old.unlink()
    return {"folder": str(folder), "files": written, "interviews": len(due["upcoming_interviews"]) - len(skipped),
            "dated_actions": len(actions), "skipped": skipped,
            "note": "Open a file to add it to your calendar. Nothing was sent anywhere."}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    con = db.connect()
    try:
        out = export(con)
    finally:
        con.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
