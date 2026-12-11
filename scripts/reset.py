"""Remove this installation's personal data. Used by /job-hunt reset.

    uv run python scripts/reset.py                      # list what exists; deletes nothing
    uv run python scripts/reset.py --delete all --yes   # delete everything listed
    uv run python scripts/reset.py --delete browser,password --yes

Parts:
    data       the tracker database, saved mail, documents, screenshots, logs, backups (data/)
    config     preferences, profile, answers and search profiles (not the examples, not companies.json)
    browser    the browser profile with its saved logins (browser-profile/)
    password   the mailbox password in the system credential store

Nothing is deleted without --yes. There is no undo: copy data/ somewhere first to keep a record.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import config
import db
import mcp_browser

PARTS = ("data", "config", "browser", "password")


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def config_files() -> list[Path]:
    folder = config.config_dir()
    found = [f for f in folder.glob("*.json") if not f.name.endswith(".example.json") and f.name != "companies.json"]
    found += [f for f in (folder / "searches").glob("*.json") if not f.name.endswith(".example.json")]
    return sorted(found)


def mail_address() -> str | None:
    try:
        return (config.load_optional().prefs.get("mail") or {}).get("address")
    except config.ConfigError:
        return None


def survey() -> dict:
    """What exists now, per part."""
    out = {}
    out["data"] = {"path": str(db.DATA), "exists": db.DATA.exists(),
                   "megabytes": round(_size(db.DATA) / 1e6, 1) if db.DATA.exists() else 0}
    files = config_files()
    out["config"] = {"files": [str(f) for f in files], "exists": bool(files)}
    profile = mcp_browser.profile_dir()
    out["browser"] = {"path": str(profile), "exists": profile.exists()}
    address = mail_address()
    stored = False
    if address:
        try:
            import secrets_setup
            stored = bool(secrets_setup.get_password(address))
        except Exception:
            stored = False
    out["password"] = {"address": address, "exists": stored}
    return out


def delete(parts: list[str]) -> dict:
    done, failed = [], []
    address = mail_address()                 # read before the config goes
    if "password" in parts and address:
        try:
            import keyring
            import secrets_setup
            keyring.delete_password(secrets_setup.SERVICE, address)
            done.append(f"password for {address}")
        except Exception as e:
            if "PasswordDeleteError" not in type(e).__name__:
                failed.append(f"password: {type(e).__name__}: {e}")
    if "browser" in parts and mcp_browser.profile_dir().exists():
        try:
            shutil.rmtree(mcp_browser.profile_dir())
            done.append(str(mcp_browser.profile_dir()))
        except OSError as e:
            failed.append(f"browser profile: {e}. Close the browser window and Claude Code, then try again.")
    if "config" in parts:
        for f in config_files():
            f.unlink()
            done.append(str(f))
    if "data" in parts and db.DATA.exists():
        try:
            shutil.rmtree(db.DATA)
            done.append(str(db.DATA))
        except OSError as e:
            failed.append(f"data: {e}")
    return {"deleted": done, "failed": failed}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Remove this installation's personal data")
    ap.add_argument("--delete", metavar="PARTS", help="comma list of: " + ", ".join(PARTS) + ", or all")
    ap.add_argument("--yes", action="store_true", help="really delete; without it nothing is removed")
    args = ap.parse_args()
    found = survey()
    if not args.delete:
        print(json.dumps({"found": found, "deleted": [],
                          "note": "Nothing was deleted. To delete: reset.py --delete <parts> --yes"}, indent=2))
        return 0
    parts = list(PARTS) if args.delete.strip() == "all" else [p.strip() for p in args.delete.split(",") if p.strip()]
    unknown = [p for p in parts if p not in PARTS]
    if unknown:
        print(json.dumps({"error": f"Unknown part(s): {', '.join(unknown)}. Choose from {', '.join(PARTS)}, or all."}))
        return 1
    if not args.yes:
        print(json.dumps({"would_delete": {p: found[p] for p in parts}, "deleted": [],
                          "note": "Nothing was deleted. Repeat with --yes once the user has confirmed."}, indent=2))
        return 0
    result = delete(parts)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
