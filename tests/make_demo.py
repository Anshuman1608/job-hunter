"""Build a dashboard and workbook from made-up data, to preview the design without touching the real tracker.

    uv run python tests/make_demo.py            # writes data/demo/dashboard.html and Job_Tracker.xlsx

Everything goes into data/demo/ (never committed); the real database is not opened.
"""
from __future__ import annotations

import datetime as dt
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "data" / "demo"
DEMO.mkdir(parents=True, exist_ok=True)
for old in DEMO.glob("tracker.db*"):
    old.unlink()
os.environ["JOB_HUNTER_DATA"] = str(DEMO)
sys.path.insert(0, str(ROOT / "scripts"))

import db  # noqa: E402
import export  # noqa: E402

random.seed(7)
COMPANIES = ["Northwind AI", "Halcyon Labs", "Bluepeak", "Kestrel Systems", "Marigold Pay", "Quanta Works",
             "Lumen Stack", "Orchard Data", "Tessellate", "Fernhill", "Solstice Cloud", "Brightwater",
             "Cobalt Forge", "Meridian Apps", "Juniper Logic", "Sable Robotics", "Harbor AI", "Pinecrest"]
TITLES = ["Senior AI Engineer", "GenAI Platform Engineer", "LLM Engineer", "Agentic Systems Engineer",
          "AI Solutions Architect", "Senior Software Engineer, AI", "Forward Deployed Engineer",
          "Applied AI Engineer", "Staff Engineer, AI Platform", "Full Stack Engineer, AI Tools"]
PLACES = [("Remote - India", 1), ("Gurugram", 1), ("Noida", 1), ("Bengaluru", 2), ("Bengaluru", 2),
          ("Hyderabad", 3), ("Chennai", 4)]
SOURCES = ["greenhouse", "ashby", "lever", "linkedin", "naukri", "himalayas"]


def main() -> None:
    con = db.connect()
    today = dt.date.today()
    stamp = lambda d, h=10: f"{d.isoformat()} {h:02d}:00:00"
    with con:
        jobs = []
        for i in range(160):
            place, tier = random.choice(PLACES)
            pre = random.randint(46, 99)
            read = random.random() < 0.45
            company, title = random.choice(COMPANIES), random.choice(TITLES)
            cur = con.execute(
                "INSERT INTO jobs (company, title, location, url, source, description, match_score, pre_score, "
                "location_tier, decision, dedupe_key, first_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (company, title, place, f"https://example.com/jobs/{i}", random.choice(SOURCES), "Demo posting.",
                 max(40, pre - random.randint(0, 18)) if read else None, pre, tier, "new", f"demo{i}", db.now()))
            jobs.append(cur.lastrowid)

        outcomes = (["applied"] * 9 + ["acknowledged"] * 7 + ["rejected"] * 6 + ["interview"] * 4 +
                    ["assessment"] * 3 + ["ghosted"] * 4 + ["offer"] + ["withdrawn"])
        for n, job_id in enumerate(random.sample(jobs, len(outcomes))):
            status = outcomes[n]
            applied = today - dt.timedelta(days=random.randint(1, 110))
            if status == "ghosted":
                applied = today - dt.timedelta(days=random.randint(45, 110))
            changed = min(today, applied + dt.timedelta(days=random.randint(1, 12)))
            con.execute("UPDATE jobs SET decision = 'applied', match_score = COALESCE(match_score, ?) WHERE id = ?",
                        (random.randint(72, 95), job_id))
            app = con.execute(
                "INSERT INTO applications (job_id, applied_at, method, status, status_updated_at) VALUES (?,?,?,?,?)",
                (job_id, stamp(applied), "greenhouse", status,
                 stamp(applied if status == "applied" else changed))).lastrowid
            con.execute("INSERT INTO status_history (application_id, old_status, new_status, changed_at) "
                        "VALUES (?, NULL, 'applied', ?)", (app, stamp(applied)))
            if status != "applied":
                con.execute("INSERT INTO status_history (application_id, old_status, new_status, changed_at, reason) "
                            "VALUES (?, 'applied', ?, ?, 'demo')", (app, status, stamp(changed)))
            company = con.execute("SELECT company FROM jobs WHERE id = ?", (job_id,)).fetchone()[0]
            if status in ("interview", "assessment", "offer"):
                email = f"recruiter{app}@{company.lower().replace(' ', '')}.example"
                contact = con.execute(
                    "INSERT INTO contacts (name, email, company, role, first_seen, last_contact) VALUES (?,?,?,?,?,?)",
                    (random.choice(["Priya Nair", "Rahul Mehta", "Sara Thomas", "Arjun Rao", "Neha Kapoor"]), email,
                     company, "recruiter", stamp(changed), stamp(changed))).lastrowid
                con.execute(
                    "INSERT INTO emails (gmail_message_id, application_id, contact_id, sender, subject, received_at, "
                    "category, summary) VALUES (?,?,?,?,?,?,?,?)",
                    (f"demo-{app}", app, contact, email, f"Next steps - {company}", stamp(changed), status,
                     {"interview": f"{company} wants to schedule a technical interview.",
                      "assessment": f"{company} sent a take-home assessment.",
                      "offer": f"{company} is preparing an offer."}[status]))
            if status == "interview":
                con.execute("INSERT INTO interviews (application_id, round, scheduled_at, mode, link, interviewer) "
                            "VALUES (?,?,?,?,?,?)",
                            (app, "Technical round", stamp(today + dt.timedelta(days=random.randint(1, 9)), 15),
                             "Video call", "https://meet.example.com/demo", "Hiring manager"))
            if status == "assessment":
                con.execute("UPDATE applications SET next_action = 'Submit the take-home assessment', "
                            "next_action_due = ? WHERE id = ?", (stamp(today + dt.timedelta(days=3)), app))
    d = export.gather(con)
    # The demo never shows the real profile.
    d["app"]["meta"]["user"] = {"name": "Riya Sharma", "first": "Riya", "initials": "RS", "headline": "Senior AI Engineer"}
    con.close()
    print("workbook:", export.build_xlsx(d))
    print("dashboard:", export.build_html(d))


if __name__ == "__main__":
    main()
