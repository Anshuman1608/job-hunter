# Job Hunter

A Claude Code skill plus local Python scripts that find jobs matching a resume, help apply to them, track every application month by month, and read Gmail for recruiter replies.

Everything runs locally and uses only free tools. See [plan.html](plan.html) for the full design.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Tracker database, CLI, Excel and HTML export | Done |
| 2 | Resume profile and job search | Done |
| 3 | Applying through a controlled browser | Built, not yet tested on a real application |
| 4 | Gmail reply sync | Done; verified against a real inbox |
| 5 | Skill wiring and extras | Done: follow-ups, ghosted detection, interview prep, analytics, resume gap report |

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
copy config\preferences.example.json config\preferences.json
copy config\profile.example.json config\profile.json
uv run python scripts/tracker.py init
```

## Using it

Start Claude Code in this folder, approve the `playwright` server from `.mcp.json` when asked, then type `/job-hunt setup` once and `/job-hunt` for each run. The skill lives in `.claude/skills/job-hunt`.

## Tracker commands

```
uv run python scripts/tracker.py --help
uv run python scripts/tracker.py add-job --company "Acme" --title "AI Engineer" --location "Remote" --url "https://..." --score 82
uv run python scripts/tracker.py apply --job-id 1 --method greenhouse
uv run python scripts/tracker.py set-status --app-id 1 --status interview --reason "recruiter email"
uv run python scripts/tracker.py stats
uv run python scripts/export.py
```

## Job search

```nuv run python scripts/search.py --dry-run
uv run python scripts/search.py
uv run python scripts/tracker.py jobs --decision new --unscored
```n
Sources: Greenhouse, Lever and Ashby company boards listed in `config/companies.json`, plus Remotive, RemoteOK, Arbeitnow, Himalayas and Jobicy. Postings are filtered by title, location tier and experience, deduplicated, given a rule-based pre-score and stored. The final match score follows [skill/reference/scoring.md](skill/reference/scoring.md).

## Gmail reply sync

Read-only IMAP with a Google app password kept in the system credential store.

```nuv run python scripts/secrets_setup.py set     # run in your own terminal; hidden prompt
uv run python scripts/gmail_sync.py
uv run python tests/test_gmail_sync.py         # offline test with a fake mailbox
```n
The inbox is opened read-only and messages are fetched without marking them read. Likely job emails are saved under `data/emails/` for Claude to classify, following [email-classification.md](.claude/skills/job-hunt/reference/email-classification.md).

## Insights

```nuv run python scripts/insights.py funnel   # reply and interview rates by source, location, role kind, month
uv run python scripts/insights.py gaps     # skills good-fit jobs ask for that the resume does not mention
```n
## Privacy

Personal data never goes into git: `data/` (tracker database, saved emails, screenshots), `browser-profile/`, and `config/*.json` are ignored. Only `*.example.json` templates are tracked. Passwords are stored in the operating system's credential store, not in files.
