# Contributing

Thanks for helping. This project applies to jobs under a real person's name, so changes are judged first on whether they keep that safe and honest, and second on what they add.

## Getting set up

```
uv sync
uv run pytest
```

The suite is offline: no network, no mailbox, and it never touches your own `data/` or `config/`. It runs on Windows, macOS and Linux in CI, and a pull request needs it green on all three.

## Ground rules

- **No personal data in the repository.** Nothing from your own `data/` or `config/`, no real resumes, no real email addresses. Test people are made up and use `.example` addresses.
- **Nothing field- or country-specific in Python.** Titles, skills, places and tags live in `presets/`, `scripts/regions.json`, `scripts/seniority.json` or the user's config. Python holds the mechanism.
- **Rules that protect an application are enforced in code**, with a test. An instruction in the skill is a second layer, not the first.
- **Search results are pinned.** `tests/fixtures/golden_v1.json` is what the recorded postings must produce. If a change alters it on purpose, regenerate it with `uv run python tests/record_fixture.py --golden` and say why in the pull request.
- Standard library first. A new dependency needs a reason.

## Adding a search preset

A preset is one JSON file in `presets/`, the starting point for a field of work.

1. Copy the closest existing file, for example `presets/software-backend.json`.
2. Fill in `_about` (one line), the four title lists, `keywords` with weights (3 for the field's core skills, 2 for common ones), a `vocabulary` group per keyword (the name first, then other spellings), and `source_tags`.
3. Leave `seniority` empty; it is filled from the user's years of experience.
4. `uv run pytest tests/test_onboarding.py` checks that every preset is a valid search profile and that each keyword has a vocabulary group.

Keep `titles.exclude` to neighbouring fields a person in this one would not want. Setup removes any exclude term that would hide the user's own title, and shows the user what the filter drops.

## Adding a country

Add an entry to `scripts/regions.json`: the country's names as `aliases`, and the region words a remote posting may use for it (`"emea"`, `"europe"`, `"eu"`) as `regions`. `uv run python scripts/config.py regions "<country>"` shows the result.

## Adding a job source

Sources live in `scripts/sources/`. A source is a function that returns a list of postings built with `common.job(...)`.

- A **job board** (one feed for many companies) goes in `boards.py` and is added to `BOARDS`.
- A **company board platform** goes in `ats.py` and is added to `ATS`. It takes `(token, display_name, keep)` and must call `keep(title, location, remote, region)` before fetching or keeping a posting's description: 0 means drop, 1 and 2 mean keep.
- Use `common.fetch_json`. Its request identifies a generic client and carries no personal details; keep it that way.
- Only public, documented feeds that allow this use. No scraping behind a login, and nothing that needs an API key.
- Add recorded sample postings and a test. The suite must stay offline.

## The submission gate

`scripts/gate.py` decides whether a browser action may run, and `tests/test_gate.py` pins its behaviour. If you change what counts as a submit control or which sites are known, add the case to the tests. Do not add browser tools to the allowlist in `.claude/settings.json`.

## Pull requests

- One change per pull request, with tests.
- Say what you ran and what you saw, including anything you could not test (a mail provider, an operating system).
- Update the README or the skill's reference notes when behaviour changes.
- The skill is written once, in `.claude/skills/job-hunt/`. After changing it, run `uv run python scripts/build_plugin.py` to regenerate the plugin's copy in `skills/job-hunt/`; never edit that copy by hand. A test fails when the two differ. `claude plugin validate .` checks the plugin files.
