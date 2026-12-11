"""Start the browser server (Playwright MCP) for Claude Code. Used by .mcp.json; not run by hand.

    uv run python scripts/mcp_browser.py            # what .mcp.json runs
    uv run python scripts/mcp_browser.py --print    # show the command instead of running it

One file for every operating system: it picks the right way to call npx, pins the server to
a version this project was tested with, and points it at the dedicated browser profile and
the screenshots folder. The browser window is visible, and logins persist in the profile.

The server's --allowed-origins option is deliberately not used: its own help says it "does
not serve as a security boundary", and an allowlist breaks application forms that load
scripts from other hosts. Which sites may be opened is checked in scripts/gate.py instead.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import db

PACKAGE = "@playwright/mcp"
VERSION = "0.0.87"            # tested with this project; change deliberately, then re-test an application
BROWSER = "chrome"


def profile_dir() -> Path:
    return Path(os.environ.get("JOB_HUNTER_BROWSER_PROFILE") or db.HOME / "browser-profile")


def on_windows() -> bool:
    return os.name == "nt"


def command() -> list[str]:
    npx = shutil.which("npx")
    if not npx:
        raise FileNotFoundError("npx was not found. Install Node.js 18 or later (https://nodejs.org), "
                                "then restart Claude Code.")
    screenshots = db.DATA / "screenshots"
    screenshots.mkdir(parents=True, exist_ok=True)
    profile_dir().mkdir(parents=True, exist_ok=True)
    args = ["-y", f"{PACKAGE}@{VERSION}", "--browser", os.environ.get("JOB_HUNTER_BROWSER") or BROWSER,
            "--user-data-dir", str(profile_dir()), "--output-dir", str(screenshots)]
    if on_windows():          # npx is a .cmd shim on Windows and has to go through the command interpreter
        return [os.environ.get("COMSPEC") or "cmd", "/c", "npx", *args]
    return [npx, *args]


def main() -> int:
    try:
        cmd = command()
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 1
    if "--print" in sys.argv[1:]:
        print(json.dumps({"command": cmd, "version": VERSION}, indent=2))
        return 0
    # the server speaks MCP over this process's own stdin and stdout
    try:
        db.HOME.mkdir(parents=True, exist_ok=True)
        return subprocess.call(cmd, cwd=str(db.HOME))      # the browser may read files under this folder
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
