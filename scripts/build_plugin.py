"""Write the plugin's copy of the skill (skills/job-hunt/) from the project's copy.

    uv run python scripts/build_plugin.py            # rewrite skills/job-hunt/
    uv run python scripts/build_plugin.py --check    # exit 1 if it is out of date

The skill is written once, in .claude/skills/job-hunt/, for people who clone the project.
An installed plugin's code lives in Claude Code's plugin folder, not in the folder the user
works in, so its copy of the skill calls the scripts by their full path
(${CLAUDE_PLUGIN_ROOT}, which Claude Code fills in) and says where the user's files are.
Edit the project copy and run this; never edit skills/job-hunt/ by hand. A test fails when
the two drift apart.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / ".claude" / "skills" / "job-hunt"
TARGET = ROOT / "skills" / "job-hunt"
RUN = 'uv run --project "${CLAUDE_PLUGIN_ROOT}" python "${CLAUDE_PLUGIN_ROOT}/scripts/'
COMMAND = re.compile(r"uv run python scripts/([\w./-]+\.py)")

# Sentences in SKILL.md that are only true for a cloned project, and what the plugin says instead.
REWORDED = [
    ("You are running the user's job search from this project folder.",
     "You are running the user's job search. The code is this plugin; the user's own files (`data/`, `config/` "
     "and the browser profile) are in their job-hunt folder: `~/job-hunter`, or the folder named by "
     "`JOB_HUNTER_HOME`. Every `data/...` and `config/...` path in these notes is inside that folder, and "
     "`config.py doctor` prints where it is."),
    ("Run every command from the project root (the folder with `pyproject.toml`):",
     "Run the scripts by their full path, as below. Where these notes shorten a command to `tracker.py ...` or "
     "`scripts/x.py ...`, run it the same way. The browser can only upload files from the folder Claude Code was "
     "started in, so before applying, check the session was started in the job-hunt folder and ask the user to "
     "restart there if not."),
    ("Config, all local and never committed:", "Config, in the job-hunt folder:"),
    ("1. `uv sync`, then `tracker.py init`.",
     '1. `uv sync --project "${CLAUDE_PLUGIN_ROOT}"`, then `tracker.py init`. Tell the user where their job-hunt '
     "folder is and that Claude Code should be started in it."),
    ("If not, the user needs to start Claude Code in this folder and approve the server from `.mcp.json`.",
     "If not, the plugin's browser server did not start; `/mcp` shows why (usually Node.js or uv is missing)."),
]


def plugin_command(text: str) -> str:
    return COMMAND.sub(lambda m: f'{RUN}{m.group(1)}"', text)


def allowed_tools() -> list[str]:
    """The project's allowlist, for the plugin's commands. Script commands only, never browser tools."""
    allow = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    rules = sorted({plugin_command(rule) for rule in allow if COMMAND.search(rule)})
    assert not any("mcp__" in r for r in rules)
    return rules


def skill_text() -> str:
    text = (SOURCE / "SKILL.md").read_text(encoding="utf-8")
    for old, new in REWORDED:
        if old not in text:
            raise SystemExit(f"build_plugin.py: SKILL.md no longer contains: {old!r}. Update REWORDED.")
        text = text.replace(old, new)
    head, body = text.split("\n---\n", 1)
    tools = "\n".join("  - '" + rule.replace("'", "''") + "'" for rule in allowed_tools())
    return f"{head}\nallowed-tools:\n{tools}\n---\n{plugin_command(body)}"


def build() -> dict[Path, str]:
    files = {TARGET / "SKILL.md": skill_text()}
    for note in sorted((SOURCE / "reference").glob("*.md")):
        files[TARGET / "reference" / note.name] = plugin_command(note.read_text(encoding="utf-8"))
    return files


def stale() -> list[str]:
    files = build()
    wrong = [str(p.relative_to(TARGET.parent.parent)) for p, text in files.items()
             if not p.exists() or p.read_text(encoding="utf-8") != text]
    extra = [str(p.relative_to(TARGET.parent.parent)) for p in TARGET.rglob("*") if p.is_file() and p not in files] \
        if TARGET.exists() else []
    return wrong + extra


def main() -> int:
    if "--check" in sys.argv[1:]:
        wrong = stale()
        print(json.dumps({"up_to_date": not wrong, "stale": wrong}, indent=2))
        return 1 if wrong else 0
    files = build()
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    for path in TARGET.rglob("*"):
        if path.is_file() and path not in files:
            path.unlink()
    print(json.dumps({"written": [str(p.relative_to(TARGET.parent.parent)) for p in files]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
