"""The company boards the search reads, and adding one from its careers page address.

    uv run python scripts/companies.py add "https://jobs.lever.co/acme" --name "Acme"
    uv run python scripts/companies.py list
    uv run python scripts/companies.py remove lever acme

`add` works out which hiring platform a careers page uses and the company's board name on it,
checks the board's public feed answers, and saves it to config/companies.local.json (yours,
never committed). The shipped config/companies.json is a starter list and is not changed.
Supported: Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from urllib.parse import parse_qs, urlsplit

import config
import db
import search
from sources.ats import ATS
from sources.common import HEADERS

# (platform, pattern over "host/path?query"). The first group is the board name.
PATTERNS = [
    ("greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/embed/job_board/?\?(?:[^\s\"'<>]*&)?for=([\w-]+)"),
    ("greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed\b)([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("workable", r"apply\.workable\.com/(?!j/|api/)([\w-]+)"),
    ("workable", r"(?<![\w.-])(?!apply\.|www\.|help\.|careers\.)([\w-]+)\.workable\.com"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/(?!oneclick-ui)([\w.-]+)"),
    ("recruitee", r"(?<![\w.-])(?!www\.|app\.|api\.|support\.)([\w-]+)\.recruitee\.com"),
]
UNSUPPORTED = {"myworkdayjobs.com": "Workday", "icims.com": "iCIMS", "taleo.net": "Taleo",
               "successfactors": "SuccessFactors", "jobs.eu.lever.co": "Lever's EU service",
               "bamboohr.com": "BambooHR", "teamtailor.com": "Teamtailor", "personio": "Personio"}


class CompanyError(Exception):
    pass


def local_path():
    return config.config_dir() / "companies.local.json"


def read_local() -> dict:
    return config._read(local_path()) or {}


def find_board(text: str) -> tuple[str, str] | None:
    """(platform, board name) from an address or from a page's HTML."""
    for kind, pattern in PATTERNS:
        found = re.search(pattern, text, re.I)
        if found:
            return kind, found.group(1).strip("./")
    return None


def fetch_page(url: str) -> str:
    request = urllib.request.Request(url, headers={**HEADERS, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read(1_500_000).decode("utf-8", "replace")


def detect(url: str) -> tuple[str, str]:
    parts = urlsplit(url if "://" in url else "https://" + url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise CompanyError("Give the web address of the company's careers page.")
    address = f"{parts.hostname}{parts.path}" + (f"?{parts.query}" if parts.query else "")
    found = find_board(address)
    if found:
        return found
    for marker, name in UNSUPPORTED.items():
        if marker in address.lower():
            raise CompanyError(f"That careers page runs on {name}, which has no public feed this tool can read. "
                               "Jobs there can still be added one at a time with /job-hunt apply <url>.")
    try:
        page = fetch_page(parts.geturl())
    except Exception as e:
        raise CompanyError(f"Could not open that page ({type(e).__name__}). Open it in a browser, go to the "
                           "list of open jobs, and give that address instead.") from None
    found = find_board(page)
    if found:
        return found
    for marker, name in UNSUPPORTED.items():
        if marker in page.lower():
            raise CompanyError(f"That careers page runs on {name}, which has no public feed this tool can read. "
                               "Jobs there can still be added one at a time with /job-hunt apply <url>.")
    raise CompanyError("No supported hiring platform was found on that page (Greenhouse, Lever, Ashby, Workable, "
                       "SmartRecruiters, Recruitee). Try the address of the page that lists the open jobs.")


def add(url: str, name: str | None) -> dict:
    kind, token = detect(url)
    shipped = search.load_companies()
    if token in (shipped.get(kind) or {}):
        return {"added": False, "platform": kind, "board": token, "name": shipped[kind][token],
                "note": "That company is already in the list."}
    try:
        found = ATS[kind](token, name or token, lambda *a: 0)
    except Exception as e:
        raise CompanyError(f"Found a {kind} board named '{token}', but its feed did not answer "
                           f"({type(e).__name__}: {str(e)[:120]}). The address may be out of date.") from None
    total = getattr(found, "total", None)
    display = name or re.sub(r"[-_.]+", " ", token).title()
    local = read_local()
    local.setdefault("_note", "Company boards you added. Key = board name, value = display name. "
                              "Added with scripts/companies.py add <careers url>.")
    local.setdefault(kind, {})[token] = display
    config._write(local_path(), local)
    return {"added": True, "platform": kind, "board": token, "name": display, "open_postings": total,
            "file": "config/companies.local.json",
            "note": "It will be read by the next search." + (
                " The board lists no postings right now." if total == 0 else "")}


def remove(kind: str, token: str) -> dict:
    local = read_local()
    if token not in (local.get(kind) or {}):
        raise CompanyError(f"'{token}' is not among the {kind} boards you added. Boards in the shipped list are "
                           "skipped by adding the company to company_blocklist in preferences.")
    name = local[kind].pop(token)
    config._write(local_path(), local)
    return {"removed": True, "platform": kind, "board": token, "name": name}


def listing() -> dict:
    companies = search.load_companies()
    local = read_local()
    con = db.connect()
    try:
        state = {r["board"]: dict(r) for r in con.execute("SELECT * FROM source_state")}
    finally:
        con.close()
    rows = []
    for kind in ATS:
        for token, name in sorted((companies.get(kind) or {}).items()):
            s = state.get(f"{kind}:{token}") or {}
            rows.append({"platform": kind, "board": token, "name": name,
                         "yours": token in (local.get(kind) or {}), "last_fetch": s.get("last_fetch_at"),
                         "postings": s.get("last_count"), "in_your_locations": s.get("last_kept"),
                         "complete": None if not s else bool(s.get("complete")), "error": s.get("error")})
    return {"boards": len(rows), "yours": sum(r["yours"] for r in rows), "companies": rows}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Company boards the search reads")
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("add", help="add a company from its careers page address")
    a.add_argument("url")
    a.add_argument("--name", help="the company's name as it should appear in the tracker")
    sub.add_parser("list", help="every board, with what the last search found on it")
    r = sub.add_parser("remove", help="remove a board you added")
    r.add_argument("platform", choices=list(ATS))
    r.add_argument("board")
    args = ap.parse_args()
    try:
        out = add(args.url, args.name) if args.command == "add" else \
            remove(args.platform, args.board) if args.command == "remove" else listing()
    except (CompanyError, config.ConfigError) as e:
        print(json.dumps({"error": str(e)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
