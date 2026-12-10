# Job Hunter

A Claude Code skill plus local Python scripts that find jobs matching a resume, help apply to them, track every application month by month, and read Gmail for recruiter replies.

Everything runs locally and uses only free tools. See [plan.html](plan.html) for the full design.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Tracker database, CLI, Excel and HTML export | Done |
| 2 | Resume profile and job search | Not started |
| 3 | Applying through a controlled browser | Not started |
| 4 | Gmail reply sync | Not started |
| 5 | Skill wiring and extras | Not started |

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
copy config\preferences.example.json config\preferences.json
uv run python scripts/tracker.py init
```

## Tracker commands

```
uv run python scripts/tracker.py --help
uv run python scripts/tracker.py add-job --company "Acme" --title "AI Engineer" --location "Remote" --url "https://..." --score 82
uv run python scripts/tracker.py apply --job-id 1 --method greenhouse
uv run python scripts/tracker.py set-status --app-id 1 --status interview --reason "recruiter email"
uv run python scripts/tracker.py stats
uv run python scripts/export.py
```

## Privacy

Personal data never goes into git: `data/` (tracker database, saved emails, screenshots), `browser-profile/`, and `config/*.json` are ignored. Only `*.example.json` templates are tracked. Passwords are stored in the operating system's credential store, not in files.
