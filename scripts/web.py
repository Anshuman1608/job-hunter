"""The local web app: a React front end over the tracker, served on this computer only.

    uv run python scripts/web.py                 # build the front end if needed, start, open the browser
    uv run python scripts/web.py --port 8765 --no-browser
    uv run python scripts/web.py --dev           # API only, for `npm run dev` in web/

What it is for: setting up with your own resume and preferences, reviewing the jobs the search
found, approving the ones to apply to, and keeping application statuses current. It never submits
an application and never contacts a job site. Approved jobs are applied to by Claude Code
(`/job-hunt apply approved`), where every submission still asks you first.

Safety: the server listens on 127.0.0.1 only, accepts requests only for its own host name, and every
API call must carry the random key printed at start (the browser gets it in the address). Other web
pages you visit cannot read or change your tracker through it.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import config
import db
import onboard
import resume as resume_mod
import tracker
from sources import sites

WEB = db.ROOT / "web"
DIST = WEB / "dist"
MAX_BODY = 12 * 1024 * 1024                  # a resume upload, base64-encoded
MAX_RESUME = 8 * 1024 * 1024
RESUME_TYPES = (".pdf", ".docx", ".txt", ".md")


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- tracker calls

def run_tracker(*argv: str):
    """Run one tracker command through its own parser and checks, in this process."""
    parser = tracker.build_parser()
    try:
        args = parser.parse_args([str(a) for a in argv])
    except SystemExit:
        raise ApiError("That request is not valid: " + " ".join(argv[:1]))
    con = db.connect()
    try:
        with con:
            return args.func(con, args)
    except (tracker.TrackerError, ValueError, config.ConfigError) as e:
        raise ApiError(str(e)) from e
    finally:
        con.close()


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    con = db.connect()
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


# ---------------------------------------------------------------- handlers

def overview(_q) -> dict:
    cfg = config.load_optional()
    counts = {r["decision"]: r["n"] for r in _rows("SELECT decision, COUNT(*) AS n FROM jobs "
                                                   "WHERE closed_at IS NULL GROUP BY decision")}
    unscored = _rows("SELECT COUNT(*) AS n FROM jobs WHERE match_score IS NULL AND closed_at IS NULL "
                     "AND decision IN ('new', 'review')")[0]["n"]
    return {
        "setup": onboard.status(),
        "stats": run_tracker("stats"),
        "due": run_tracker("due"),
        "jobs": {"by_decision": counts, "unscored": unscored},
        "sites": sites.enabled(cfg) if cfg.prefs else {},
        "name": (cfg.profile or {}).get("name") or "",
        "limits": {"min_match_score": (cfg.prefs or {}).get("min_match_score"),
                   "max_applications_per_run": (cfg.prefs or {}).get("max_applications_per_run")},
    }


JOB_COLUMNS = ("id AS job_id, company, title, location, location_tier, remote, source, url, posted_date, salary, "
               "pre_score, match_score, match_notes, eligibility, eligibility_reason, decision, skip_reason, "
               "first_seen, closed_at, changed_since_scored")


def list_jobs(q) -> list[dict]:
    where, params = ["1 = 1"], []
    decision = q.get("decision")
    if decision:
        wanted = [d for d in decision.split(",") if d in db.JOB_DECISIONS]
        if not wanted:
            raise ApiError("Unknown decision.")
        where.append(f"decision IN ({','.join('?' * len(wanted))})")
        params += wanted
    if q.get("source"):
        where.append("source = ?"); params.append(q["source"])
    if q.get("q"):
        where.append("(lower(company) LIKE ? OR lower(title) LIKE ? OR lower(location) LIKE ?)")
        params += [f"%{q['q'].lower()}%"] * 3
    if q.get("min_score"):
        where.append("COALESCE(match_score, pre_score) >= ?"); params.append(int(q["min_score"]))
    if q.get("closed") != "1":
        where.append("closed_at IS NULL")
    limit = max(1, min(int(q.get("limit") or 200), 500))
    return _rows(f"SELECT {JOB_COLUMNS} FROM jobs WHERE {' AND '.join(where)} "
                 "ORDER BY COALESCE(match_score, pre_score) DESC, location_tier, first_seen DESC LIMIT ?",
                 (*params, limit))


def get_job(job_id: int) -> dict:
    job = run_tracker("job", "--job-id", job_id)
    app = _rows("SELECT id AS app_id, status, applied_at FROM applications WHERE job_id = ?", (job_id,))
    job["application"] = app[0] if app else None
    return job


def decide(job_id: int, body: dict) -> dict:
    decision = body.get("decision")
    if decision not in ("new", "review", "shortlisted", "approved", "skipped"):
        raise ApiError("decision must be new, review, shortlisted, approved or skipped.")
    argv = ["decide-job", "--job-id", job_id, "--decision", decision]
    if body.get("reason"):
        argv += ["--reason", str(body["reason"])[:300]]
    elif decision == "skipped":
        argv += ["--reason", "skipped in the web app"]
    return run_tracker(*argv)


def list_applications(q) -> list[dict]:
    con = db.connect()
    try:
        rows = db.applications(con, "a.status = ?", (q["status"],)) if q.get("status") else db.applications(con)
    finally:
        con.close()
    return rows


def set_status(app_id: int, body: dict) -> dict:
    status = body.get("status")
    if status not in db.STATUSES:
        raise ApiError("Unknown status.")
    argv = ["set-status", "--app-id", app_id, "--status", status, "--reason", str(body.get("reason") or "web app")[:300]]
    if body.get("force"):
        argv.append("--force")
    return run_tracker(*argv)


def set_next(app_id: int, body: dict) -> dict:
    argv = ["set-next", "--app-id", app_id, "--action", str(body.get("action") or "")[:300]]
    if body.get("due"):
        argv += ["--due", str(body["due"])]
    return run_tracker(*argv)


def add_note(app_id: int, body: dict) -> dict:
    text = str(body.get("text") or "").strip()
    if not text:
        raise ApiError("A note needs some text.")
    return run_tracker("note", "--app-id", app_id, "--text", text[:2000])


# ---------------------------------------------------------------- setup

def settings(_q) -> dict:
    cfg = config.load_optional()
    profile = cfg.profile or {}
    saved = (config.config_dir() / "preferences.json").exists()
    return {
        "preferences_saved": saved,
        "preferences": {k: v for k, v in (cfg.prefs or {}).items() if not k.startswith("_")},
        "profile": {k: profile.get(k) for k in ("name", "headline", "current_title", "experience_years",
                                                "target_roles", "skills", "location") if k in profile},
        "search": {"site_queries": sites.queries(cfg) if cfg.search else [],
                   "titles": (cfg.search or {}).get("titles", {}),
                   "keywords": sorted((cfg.search or {}).get("keywords", {}))},
        "sites": {name: {"label": info["label"], "note": info["note"], "default_mode": info["default_mode"],
                         "countries": info.get("countries") or [],
                         "mode": (cfg.prefs.get("sites") or {}).get(name) if cfg.prefs else None}
                  for name, info in sites.SITES.items()},
        "modes": list(config.SITE_MODES),
        "resume": config.resume_meta(),
        "validation": config.validate() if saved else None,
    }


def upload_resume(body: dict) -> dict:
    name = Path(str(body.get("filename") or "")).name
    if not name.lower().endswith(RESUME_TYPES):
        raise ApiError("Upload a PDF, DOCX, TXT or Markdown file.")
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name)[:120]
    try:
        raw = base64.b64decode(str(body.get("content") or ""), validate=True)
    except ValueError:
        raise ApiError("The file did not arrive intact; try again.")
    if not raw or len(raw) > MAX_RESUME:
        raise ApiError("The file is empty or larger than 8 MB.")
    folder = db.DATA / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(raw)
    try:
        return resume_mod.extract(path)
    except resume_mod.ResumeError as e:
        raise ApiError(str(e)) from e


def _strings(value, field: str, limit: int = 50) -> list[str]:
    if value in (None, ""):
        return []
    items = value if isinstance(value, list) else re.split(r"[\n,]", str(value))
    out = [str(v).strip()[:120] for v in items if str(v).strip()]
    if len(out) > limit:
        raise ApiError(f"Too many entries in {field}.")
    return out


def save_preferences(body: dict) -> dict:
    """First-time preferences, or a full rewrite of them, through onboard.py's own checks."""
    country = str(body.get("country") or "").strip()
    if not country:
        raise ApiError("Say which country you live and work in.")
    number = lambda key, kind=float: kind(body[key]) if body.get(key) not in (None, "") else None
    site_args = []
    for name, mode in (body.get("sites") or {}).items():
        if name in sites.SITES and mode in config.SITE_MODES:
            site_args.append(f"{name}={mode}")
    args = argparse.Namespace(
        country=country, city=_strings(body.get("cities"), "cities", 10), remote=body.get("remote") or "first",
        currency=(str(body.get("currency") or "").strip() or None), salary_period=body.get("salary_period") or "year",
        current_salary=number("current_salary"), expected_salary=number("expected_salary"),
        notice_days=number("notice_days", int), mail=(str(body.get("mail") or "").strip() or None),
        mail_host=(str(body.get("mail_host") or "").strip() or None),
        block=_strings(body.get("company_blocklist"), "company_blocklist", 200),
        wish=_strings(body.get("company_wishlist"), "company_wishlist", 200),
        discreet=bool(body.get("discreet", True)), min_score=int(body.get("min_match_score") or 70),
        max_per_run=int(body.get("max_applications_per_run") or 10),
        max_age_days=int(body.get("max_posting_age_days") or 21), site=site_args, force=True)
    if args.remote not in ("first", "last", "no"):
        raise ApiError("remote must be first, last or no.")
    try:
        return onboard.write_preferences(args)
    except (onboard.SetupError, config.ConfigError) as e:
        raise ApiError(str(e)) from e


def save_site(body: dict) -> dict:
    site, mode = str(body.get("site") or ""), str(body.get("mode") or "")
    if site not in sites.SITES or mode not in config.SITE_MODES:
        raise ApiError("Unknown site or mode.")
    try:
        return onboard.write_site(argparse.Namespace(site=site, mode=mode))
    except onboard.SetupError as e:
        raise ApiError(str(e)) from e


def site_plan(_q) -> dict:
    cfg = config.load_optional()
    if not (cfg.prefs and cfg.search):
        return {"sites": [], "note": "Finish setup first."}
    return {"sites": [{"site": s, "label": sites.SITES[s]["label"], "mode": m,
                       "pages": sites.search_urls(s, cfg)} for s, m in sites.enabled(cfg).items()]}


# ---------------------------------------------------------------- routing

ROUTES = [
    ("GET", r"/api/overview", lambda m, q, b: overview(q)),
    ("GET", r"/api/jobs", lambda m, q, b: list_jobs(q)),
    ("GET", r"/api/jobs/(\d+)", lambda m, q, b: get_job(int(m[1]))),
    ("POST", r"/api/jobs/(\d+)/decision", lambda m, q, b: decide(int(m[1]), b)),
    ("GET", r"/api/applications", lambda m, q, b: list_applications(q)),
    ("GET", r"/api/applications/(\d+)", lambda m, q, b: run_tracker("show", "--app-id", int(m[1]))),
    ("POST", r"/api/applications/(\d+)/status", lambda m, q, b: set_status(int(m[1]), b)),
    ("POST", r"/api/applications/(\d+)/next", lambda m, q, b: set_next(int(m[1]), b)),
    ("POST", r"/api/applications/(\d+)/note", lambda m, q, b: add_note(int(m[1]), b)),
    ("GET", r"/api/settings", lambda m, q, b: settings(q)),
    ("POST", r"/api/setup/resume", lambda m, q, b: upload_resume(b)),
    ("POST", r"/api/setup/preferences", lambda m, q, b: save_preferences(b)),
    ("POST", r"/api/setup/site", lambda m, q, b: save_site(b)),
    ("GET", r"/api/site-plan", lambda m, q, b: site_plan(q)),
]


def make_handler(token: str, allowed_hosts: set[str], static: Path | None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "JobHunter"

        def log_message(self, fmt, *args):          # quiet: no request lines in the terminal
            pass

        def _send(self, status: int, body: bytes, kind: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return (self.headers.get("Host") or "").lower() in allowed_hosts

        def _api(self, method: str) -> None:
            if not secrets.compare_digest(self.headers.get("X-Job-Hunter-Key") or "", token):
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or wrong key. Open the address "
                                                                     "that web.py printed when it started."})
            parts = urlsplit(self.path)
            query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
            body = {}
            if method == "POST":
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Send JSON."})
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Too large."})
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Not JSON."})
                if not isinstance(body, dict):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Send a JSON object."})
            for verb, pattern, fn in ROUTES:
                m = re.fullmatch(pattern, parts.path)
                if m and verb == method:
                    try:
                        return self._json(HTTPStatus.OK, fn(m, query, body))
                    except ApiError as e:
                        return self._json(e.status, {"error": str(e)})
                    except Exception as e:           # one bad request must not stop the server
                        return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(e).__name__}: {e}"})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "No such endpoint."})

        def _static(self) -> None:
            if static is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "The front end is not built. Run: cd web && "
                                                                  "npm install && npm run build"})
            path = urlsplit(self.path).path
            target = (static / path.lstrip("/")).resolve()
            if not target.is_relative_to(static.resolve()) or not target.is_file():
                target = static / "index.html"                     # the app handles its own routes
            kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            csp = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                   "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self._send(HTTPStatus.OK, target.read_bytes(), kind, {"Content-Security-Policy": csp})

        def do_GET(self):
            if not self._host_ok():
                return self._json(HTTPStatus.MISDIRECTED_REQUEST, {"error": "Wrong host."})
            return self._api("GET") if self.path.startswith("/api/") else self._static()

        do_HEAD = do_GET

        def do_POST(self):
            if not self._host_ok():
                return self._json(HTTPStatus.MISDIRECTED_REQUEST, {"error": "Wrong host."})
            if not self.path.startswith("/api/"):
                return self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Not allowed."})
            return self._api("POST")

    return Handler


def build_front_end() -> str | None:
    """Build web/dist with npm if it is missing. Returns an error message, or None."""
    if (DIST / "index.html").exists():
        return None
    npm = shutil.which("npm")
    if not npm:
        return "npm was not found. Install Node.js 18 or later, then run this again."
    for step in (["install", "--no-audit", "--no-fund"], ["run", "build"]):
        cmd = [npm, *step] if sys.platform != "win32" else ["cmd", "/c", "npm", *step]
        if subprocess.call(cmd, cwd=str(WEB)) != 0:
            return f"`npm {' '.join(step)}` failed in {WEB}."
    return None


def serve(port: int, token: str | None = None, static: Path | None = DIST):
    token = token or secrets.token_urlsafe(24)
    hosts: set[str] = set()                  # filled once the port is known (port 0 picks a free one)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(token, hosts, static))
    bound = server.server_address[1]
    hosts.update({f"127.0.0.1:{bound}", f"localhost:{bound}"})
    url = f"http://127.0.0.1:{bound}/#key={token}"
    return server, url


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Start the local job hunter web app")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--dev", action="store_true", help="API only, for the Vite dev server (npm run dev)")
    a = ap.parse_args()
    static = None
    if not a.dev:
        problem = build_front_end()
        if problem:
            print(problem, file=sys.stderr)
            return 1
        static = DIST
    con = db.connect()                       # creates the database on first use
    con.close()
    try:
        server, url = serve(a.port, static=static)
    except OSError as e:
        print(f"Could not listen on port {a.port}: {e}. Try --port with another number.", file=sys.stderr)
        return 1
    print(f"Job Hunter is running. Open: {url}")
    if a.dev:
        print("Dev mode: start the front end with `npm run dev` in web/ and open the address it prints, "
              f"adding #key={url.split('#key=')[1]}")
    print("Press Ctrl+C to stop.")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
