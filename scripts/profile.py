"""Extract the resume text so Claude can build or refresh config/profile.json.

    uv run python scripts/profile.py            # resume path comes from config/preferences.json
    uv run python scripts/profile.py --resume "C:\\path\\resume.pdf"

Writes data/resume.txt (never committed) and prints where it went.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pypdf import PdfReader

import db


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--resume")
    args = ap.parse_args()
    path = args.resume
    if not path:
        prefs = json.loads((db.ROOT / "config" / "preferences.json").read_text(encoding="utf-8"))
        path = prefs.get("resume_path")
    if not path or not Path(path).exists():
        print(json.dumps({"error": f"Resume not found: {path}"}))
        return 1
    text = "\n\n".join((page.extract_text() or "").strip() for page in PdfReader(path).pages)
    db.DATA.mkdir(parents=True, exist_ok=True)
    target = db.DATA / "resume.txt"
    target.write_text(text, encoding="utf-8")
    print(json.dumps({"resume": str(path), "text_file": str(target), "characters": len(text),
                      "profile_exists": (db.ROOT / "config" / "profile.json").exists()}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
