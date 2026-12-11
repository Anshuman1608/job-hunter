"""The unattended check: read new mail, search for jobs, list what is due. It never applies.

    uv run python scripts/scheduled.py run            # do the check now
    uv run python scripts/scheduled.py commands       # how to make the operating system run it daily
    uv run python scripts/scheduled.py last           # the result of the last check

No Claude session is involved: only the scripts run, so nothing is scored, classified or sent.
Mail that looks relevant is left in data/emails/pending.json and new jobs in the tracker for
the next /job-hunt session. The run is recorded with type "scheduled"; while it is open the
submission gate refuses every application, and it is always closed again at the end.

A desktop notification is shown only when something is waiting for the user. It carries
counts only, never a company name, a subject line or any other text from outside.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import config
import db

SCRIPTS = Path(__file__).resolve().parent
SESSION_HOURS = 2          # a run opened this recently by a session is left alone
SEARCH_TIMEOUT = 20 * 60
MAIL_TIMEOUT = 5 * 60
TASK_NAME = "Job Hunter check"


def out_dir() -> Path:
    return db.DATA / "scheduled"


def run_script(name: str, args: list[str], timeout: int) -> dict:
    """Run one of the project's scripts and return the JSON it prints, or an error."""
    try:
        done = subprocess.run([sys.executable, str(SCRIPTS / name), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, cwd=str(db.ROOT))
    except subprocess.TimeoutExpired:
        return {"error": f"{name} did not finish in {timeout // 60} minutes"}
    except OSError as e:
        return {"error": f"{name} could not start: {e}"}
    text = done.stdout.strip()
    try:
        result = json.loads(text[text.index("{"):]) if "{" in text else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        tail = (done.stderr or text).strip().splitlines()[-1:] or ["no output"]
        return {"error": f"{name} failed: {tail[0][:300]}"}
    return result


def mail_ready() -> tuple[bool, str]:
    address = (config.load_optional().prefs.get("mail") or {}).get("address")
    if not address:
        return False, "no mail address in preferences"
    try:
        import secrets_setup
        if not secrets_setup.get_password(address):
            return False, "no mailbox password stored"
    except Exception as e:                       # no credential store on this machine, or it is locked
        return False, f"the credential store could not be read: {e}"
    return True, ""


def session_in_progress(con) -> dict | None:
    row = con.execute("SELECT id, type, started_at FROM runs WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()
    if not row or row["type"] == "scheduled":
        return None
    try:
        started = dt.datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return dict(row) if dt.datetime.now() - started < dt.timedelta(hours=SESSION_HOURS) else None


def waiting(summary: dict) -> list[str]:
    """The lines of the notification: what is waiting for the user. Counts only."""
    def count(n: int, one: str, many: str) -> str:
        return f"{n} {one if n == 1 else many}"

    lines = []
    due = summary.get("due") or {}
    if due.get("interviews_within_2_days"):
        lines.append(count(due["interviews_within_2_days"], "interview in the next two days",
                           "interviews in the next two days"))
    if (summary.get("mail") or {}).get("candidates"):
        lines.append(count(summary["mail"]["candidates"], "email to read", "emails to read"))
    if (summary.get("search") or {}).get("new_jobs"):
        lines.append(count(summary["search"]["new_jobs"], "new job", "new jobs"))
    if due.get("overdue_actions"):
        lines.append(count(due["overdue_actions"], "action overdue", "actions overdue"))
    if due.get("followups_due"):
        lines.append(count(due["followups_due"], "follow-up due", "follow-ups due"))
    if summary.get("problems"):
        lines.append(count(len(summary["problems"]), "step failed", "steps failed"))
    return lines


def notify(title: str, text: str) -> str:
    """Show a desktop notification. Returns 'shown' or why not. The text goes in as data, never as code."""
    system = platform.system()
    try:
        if system == "Windows":
            script = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                      "$n = New-Object System.Windows.Forms.NotifyIcon; "
                      "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
                      "$n.ShowBalloonTip(10000, $env:JOB_HUNTER_NOTE_TITLE, $env:JOB_HUNTER_NOTE_TEXT, 'Info'); "
                      "Start-Sleep -Seconds 6; $n.Dispose()")
            env = {**os.environ, "JOB_HUNTER_NOTE_TITLE": title, "JOB_HUNTER_NOTE_TEXT": text}
            done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                  env=env, capture_output=True, timeout=30)
        elif system == "Darwin":
            done = subprocess.run(["osascript", "-e", "on run argv", "-e",
                                   "display notification (item 2 of argv) with title (item 1 of argv)",
                                   "-e", "end run", title, text], capture_output=True, timeout=30)
        else:
            if not shutil.which("notify-send"):
                return "not shown: notify-send is not installed"
            done = subprocess.run(["notify-send", "--", title, text], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return f"not shown: {e}"
    return "shown" if done.returncode == 0 else f"not shown: exit code {done.returncode}"


def check(campaign: str = "default", mail: bool = True, search: bool = True, show: bool = True) -> dict:
    summary: dict = {"started_at": db.now(), "campaign": campaign, "problems": []}
    con = db.connect()
    try:
        busy = session_in_progress(con)
        if busy:
            summary.update({"skipped": True, "finished_at": db.now(),
                            "why": f"a {busy['type']} run started at {busy['started_at']} is still open"})
            return summary
        con.execute("UPDATE runs SET status = 'interrupted' WHERE status = 'running'")
        run_id = con.execute("INSERT INTO runs (started_at, type, status) VALUES (?, 'scheduled', 'running')",
                             (db.now(),)).lastrowid
        con.commit()
    finally:
        con.close()
    summary["run_id"] = run_id

    try:
        if mail:
            ready, why = mail_ready()
            if ready:
                got = run_script("mail_sync.py", [], MAIL_TIMEOUT)
                if "error" in got:
                    summary["problems"].append(got["error"])
                    summary["mail"] = {"error": got["error"]}
                else:
                    summary["mail"] = {"candidates": got.get("candidates", 0),
                                       "more_remaining": bool(got.get("more_remaining")),
                                       "pending_file": got.get("pending_file")}
            else:
                summary["mail"] = {"skipped": why}
        if search:
            got = run_script("search.py", ["--campaign", campaign, "--top", "0"], SEARCH_TIMEOUT)
            if "error" in got:
                summary["problems"].append(got["error"])
                summary["search"] = {"error": got["error"]}
            else:
                summary["search"] = {k: got.get(k) for k in ("new_jobs", "for_review", "fetched_total")}
                summary["search"].update({
                    "closed": len(got.get("closed") or []), "reposted": len(got.get("reposted") or []),
                    "changed_since_scored": len(got.get("changed_since_scored") or []),
                    "source_errors": len(got.get("errors") or [])})
        con = db.connect()
        try:
            prefs = config.load_optional().prefs
            due = db.due_items(con, prefs["followup_after_days"], prefs["ghosted_after_days"])
        finally:
            con.close()
        soon = (db.today() + dt.timedelta(days=2)).isoformat()
        summary["due"] = {
            "interviews_within_2_days": sum(1 for i in due["upcoming_interviews"] if (i["scheduled_at"] or "")[:10] <= soon),
            "upcoming_interviews": len(due["upcoming_interviews"]),
            "overdue_actions": sum(1 for a in due["next_actions"] if a["overdue"]),
            "followups_due": len(due["followups_due"]),
            "ghost_candidates": len(due["ghost_candidates"]),
        }
    except Exception as e:                              # the run must still be closed below
        summary["problems"].append(f"the check stopped early: {e}")
    finally:
        con = db.connect()
        try:
            con.execute(
                "UPDATE runs SET finished_at = ?, status = 'finished', jobs_found = ?, emails_processed = 0, "
                "notes = ? WHERE id = ?",
                (db.now(), (summary.get("search") or {}).get("new_jobs") or 0,
                 "scheduled check" + ("; " + "; ".join(summary["problems"])[:500] if summary["problems"] else ""),
                 run_id))
            con.commit()
        finally:
            con.close()

    summary["finished_at"] = db.now()
    summary["waiting"] = waiting(summary)
    if not summary["waiting"]:
        summary["notification"] = "not shown: nothing is waiting"
    elif not show:
        summary["notification"] = "not shown: turned off"
    else:
        summary["notification"] = notify("Job Hunter", ", ".join(summary["waiting"]) + ". Open Claude Code and run /job-hunt.")
    return summary


def save(summary: dict) -> None:
    folder = out_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "last.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    with (folder / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(summary, ensure_ascii=False) + "\n")


def commands(time: str = "09:00") -> dict:
    """The command that makes the operating system run the check daily. Printed, never run from here."""
    hour, minute = (int(x) for x in time.split(":"))
    uv = shutil.which("uv") or "uv"
    root = str(db.ROOT)
    moved = (" This is an installed plugin: its folder changes when the plugin is updated, so after an update "
             "remove the entry and add it again with the command printed then.") if db.installed_as_plugin() else ""
    if platform.system() == "Windows":
        action = f'\\"{uv}\\" run --directory \\"{root}\\" python scripts\\scheduled.py run'
        return {
            "system": "Windows Task Scheduler",
            "add": f'schtasks /Create /TN "{TASK_NAME}" /SC DAILY /ST {hour:02d}:{minute:02d} /TR "{action}"',
            "remove": f'schtasks /Delete /TN "{TASK_NAME}" /F',
            "see": f'schtasks /Query /TN "{TASK_NAME}"',
            "note": "Run the add command yourself in a terminal. The task runs only while you are signed in, "
                    "and a console window shows briefly when it starts." + moved,
        }
    line = (f'{minute} {hour} * * * cd "{root}" && "{uv}" run python scripts/scheduled.py run '
            f'>> "{out_dir() / "cron.log"}" 2>&1')
    return {
        "system": "cron",
        "add": f'( crontab -l 2>/dev/null; echo \'{line}\' ) | crontab -',
        "remove": "crontab -e    # then delete the line that mentions scheduled.py",
        "see": "crontab -l",
        "note": "Run the add command yourself in a terminal. Under cron the desktop notification and the "
                "password store may not be reachable (no desktop session); the check still writes "
                "data/scheduled/last.json, and /job-hunt reads it at the start of the next session." + moved,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Unattended check: mail, search, what is due. Never applies.")
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="do the check now")
    r.add_argument("--campaign", default="default")
    r.add_argument("--no-mail", action="store_true")
    r.add_argument("--no-search", action="store_true")
    r.add_argument("--no-notify", action="store_true")
    c = sub.add_parser("commands", help="print the command that schedules the daily check")
    c.add_argument("--time", default="09:00", help="HH:MM, local time")
    sub.add_parser("last", help="the result of the last check")
    args = ap.parse_args()

    if args.command == "commands":
        try:
            out = commands(args.time)
        except ValueError:
            out = {"error": "Give the time as HH:MM, for example 09:00."}
    elif args.command == "last":
        path = out_dir() / "last.json"
        out = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"note": "No scheduled check has run yet."}
    else:
        out = check(args.campaign, mail=not args.no_mail, search=not args.no_search, show=not args.no_notify)
        save(out)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
