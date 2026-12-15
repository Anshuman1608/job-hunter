# Job Hunter

**A job search that runs itself from Claude Code.** It finds openings that match your resume, helps you apply, tracks every application month by month, and reads your inbox for recruiter replies. Your tracker, mail and documents stay on your own machine, and it needs no paid service beyond Claude Code itself. Works on Windows, macOS and Linux.

![The dashboard overview, shown with made-up demo data](docs/dashboard.png)

<sub>Demo data. Build the same view yourself with `uv run python tests/make_demo.py`.</sub>

## Contents

- [What it does](#what-it-does)
- [How it fits together](#how-it-fits-together)
- [Requirements](#requirements)
- [Setup](#setup)
- [The `/job-hunt` commands](#the-job-hunt-commands)
- [A typical run](#a-typical-run)
- [LinkedIn and Naukri](#linkedin-and-naukri)
- [The web app](#the-web-app)
- [The tracker: dashboard and workbook](#the-tracker-dashboard-and-workbook)
- [Configuration](#configuration)
- [Running the scripts directly](#running-the-scripts-directly)
- [Safety rules](#safety-rules)
- [Privacy](#privacy)
- [Responsible use](#responsible-use)
- [Project layout](#project-layout)
- [Limits and status](#limits-and-status)

## What it does

| | |
|---|---|
| **Finds jobs** | Searches about 100 company career boards (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee), five remote job boards, and LinkedIn and Naukri in your own signed-in browser, then filters by title, location and experience. Add any company on those platforms by its careers page address. |
| **Keeps the list honest** | Notices when a posting has closed, been reposted, or changed since it was scored, and never offers a closed one. |
| **Scores them** | A rule-based estimate first, then Claude reads the full posting and gives a match score with the reasons and the main gap. |
| **Applies** | Fills application forms in a real Chrome window through Playwright, including LinkedIn Easy Apply and Naukri. You approve each submission before it is sent. |
| **Web app** | A local React app for setup (upload your resume, choose where you want to work and which sites to use), reviewing and approving jobs, and keeping applications up to date. |
| **Tracks** | One local database feeds an Excel workbook with a sheet per month and an interactive dashboard. |
| **Reads replies** | Opens your mailbox read-only, finds mail about your applications, updates their status and saves recruiter contacts. |
| **Follows up** | Flags quiet applications, drafts follow-up emails, writes interview prep notes, and reports which skills good-fit jobs ask for that your resume lacks. |

## How it fits together

There are three parts, and Claude Code picks up two of them automatically when you start it in this folder.

| Part | Where | What it is |
|---|---|---|
| **The skill** | `.claude/skills/job-hunt/` | Instructions that give Claude the `/job-hunt` command and the rules it follows. |
| **The browser server** | `.mcp.json` | Registers the [Playwright MCP](https://github.com/microsoft/playwright-mcp) server, which lets Claude drive Chrome to fill forms. A hook in `.claude/settings.json` checks every browser action before it happens. |
| **The scripts** | `scripts/` | Plain Python that does the search, the tracking, the mail sync and the exports. Claude calls these; you can too. |

```
 job boards ──► search.py ──┐
                            ▼
 your inbox ──► mail_sync.py ───► tracker.db ──► export.py ──► Job_Tracker.xlsx
                            ▲                              └─► dashboard.html
 Chrome (Playwright) ◄── Claude, following the job-hunt skill
```

The database is the single source of truth. The workbook and the dashboard are rebuilt from it and never edited by hand.

## Requirements

- [Claude Code](https://claude.com/claude-code)
- Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/)
- Node.js 18 or newer (for `npx`, which starts the browser server, and to build the web app) and Google Chrome
- A mailbox that allows IMAP with an app password (Gmail, Outlook, Yahoo, iCloud, Fastmail, Zoho, or any IMAP server), if you want reply sync

No API keys are needed. The same files work on Windows, macOS and Linux; on Linux the mailbox password needs a desktop keyring (GNOME Keyring or KWallet).

| | Install |
|---|---|
| Windows | `winget install astral-sh.uv OpenJS.NodeJS.LTS Google.Chrome` |
| macOS | `brew install uv node` and `brew install --cask google-chrome` |
| Linux | uv from [docs.astral.sh/uv](https://docs.astral.sh/uv/), Node.js from your package manager or [nodejs.org](https://nodejs.org), and Chrome from [google.com/chrome](https://www.google.com/chrome/) |

## Setup

There are two ways to install. Cloning is the tested one; the plugin is newer.

### As a plugin (no clone)

In Claude Code:

```
/plugin marketplace add Anshuman1608/job-hunter
/plugin install job-hunter@job-hunter
```

Then make a folder for your job search, start Claude Code in it, and run the setup:

```
mkdir ~/job-hunter
cd ~/job-hunter
claude
/job-hunter:job-hunt setup
```

(`/job-hunt setup` works too, unless another skill already uses that name.)

- **Your files** (tracker, config, resume copy, browser logins) live in `~/job-hunter`, never in the plugin's own folder, so a plugin update does not touch them. To use another folder, set the environment variable `JOB_HUNTER_HOME` to it before starting Claude Code.
- **Start Claude Code in that folder.** The browser can only upload files from the folder the session was started in, and your resume is in there.
- **Update** with `/plugin update job-hunter@job-hunter`, then `/reload-plugins`. The database upgrades itself on the next run and keeps a backup first.
- **Remove** with `/plugin uninstall job-hunter@job-hunter`. Your files stay; `/job-hunt reset` deletes them if you want that, so run it before uninstalling.
- The submission gate and the browser server come with the plugin. You will be asked to approve more commands than in a cloned project, because a plugin cannot ship a permission list; it pre-approves its own read-only script commands through the skill, and never a browser action.

What has and has not been checked: the plugin passes `claude plugin validate`, Claude Code resolves its browser server to the plugin's folder, and the scripts, the doctor and the gate were run from a copy laid out like an installed plugin with the files in a separate folder. An install from the marketplace followed by a full setup has not been done yet, and the plugin files have to be on the repository's default branch before the two commands above can find them.

### By cloning

**1. Get the code and install**

```
git clone <this repository's URL>
cd job-hunter
uv sync
```

**2. Start Claude Code in this folder**

```
claude
```

Approve the `playwright` server when Claude Code asks. It only offers servers from the folder it was started in. To check the installation at any time, run `/job-hunt doctor`.

**3. Run the guided setup**

```
/job-hunt setup
```

Claude walks you through the rest:

1. Creates the tracker database.
2. Reads your resume (PDF, DOCX, text or Markdown) and builds `config/profile.json` from it, recording only what the resume says. A check compares the two, so a skill or employer the resume does not mention is caught.
3. Asks what the resume cannot say: the roles you want next, your country and cities in priority order, pay expectations, companies to skip.
4. Builds the search from your resume and one of the starting presets in `presets/` (backend, frontend, mobile, AI, data, DevOps, security, product, design, marketing), or from your resume alone if none fits.
5. Shows a preview: how many current postings pass, the best ones, and the ones the title filter dropped with the term that dropped each. You say what to change ("I do want data roles", "nothing in sales") until it looks right.
6. Opens the job sites you use so you can log in yourself. Claude never sees or types a password.

You do not edit any file. When your resume changes, run `/job-hunt profile`.

**4. Connect your mailbox (optional)**

Create an app password with your mail provider (for Gmail: [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords), with 2-step verification on), then run this in your own terminal, not in the chat:

```
uv run python scripts/secrets_setup.py set
```

You type the password at a hidden prompt and it goes into your operating system's credential store. It is never written to a file. The mailbox is only ever opened read-only.

## The `/job-hunt` commands

Type these in Claude Code, inside this folder.

| Command | What happens |
|---|---|
| `/job-hunt` | The full run: read replies, show what needs you, search, score, show a shortlist, apply to what you approve, rebuild the tracker. |
| `/job-hunt setup` | First-time setup, as above. Safe to run again. |
| `/job-hunt search` | Search and score only. Shows the shortlist and does not apply. |
| `/job-hunt apply <url or job id>` | Apply to one job and track it. Job ids are shown on the dashboard. |
| `/job-hunt apply approved` | Apply to the jobs you approved in the web app, best match first, up to your per-run limit. Each submission still asks you. |
| `/job-hunt sites` | Shows how LinkedIn and Naukri are set up (`assisted`, `approve` or `off`) and changes it when you ask. |
| `/job-hunt web` | Reminds you how to start the web app. |
| `/job-hunt check` | Read your mailbox for replies, update statuses and contacts, rebuild the tracker. |
| `/job-hunt status` | Numbers so far, then interviews, deadlines and follow-ups that are due. |
| `/job-hunt followup` | Draft follow-up emails for applications that have gone quiet. Drafts only; nothing is sent. |
| `/job-hunt prep <company>` | An interview prep note for that company and role. |
| `/job-hunt insights` | Reply rates by source and location, and the skills good-fit jobs ask for that your resume does not mention. |
| `/job-hunt feedback` | What your own choices (applied and shortlisted against skipped) say about the search: keywords and title words to weigh up or down. Suggestions with counts; nothing changes unless you agree. |
| `/job-hunt tailor <job id>` | A resume variant for one job: your own skills, highlights and bullet points, reordered and selected. It cannot add or reword anything, and you read it before it is used. |
| `/job-hunt contacts <company>` | People you already know there (from your mail and what you told Claude) and a draft note to one of them. Drafts only; nobody is looked up online. |
| `/job-hunt calendar` | Writes calendar files (`.ics`) for upcoming interviews and dated follow-ups into `data/calendar/`. Open one to add it to your calendar. |
| `/job-hunt schedule` | Shows the command that makes your computer run a daily check (mail, search, what is due) with a notification. You run that command yourself; the check never applies. |
| `/job-hunt why <company or title>` | Why a job was stored, dropped, or never shown. |
| `/job-hunt doctor` | Checks the installation: tools, config, database, stored mail password. |
| `/job-hunt add-company <careers page address>` | Adds a company's board to the search, if it runs on a supported hiring platform. |
| `/job-hunt profile` | Your resume changed: re-reads it, updates the profile and proposes changes to the search. |
| `/job-hunt reset` | Lists your personal data (tracker, config, browser logins, stored password) and deletes the parts you choose, after you confirm. |

You can also just say what happened, with or without the command:

```
/job-hunt I applied to Acme for the Staff Engineer role yesterday
/job-hunt mark the Acme application as rejected
/job-hunt Acme scheduled a technical interview on 18 Dec at 3pm
/job-hunt what is still pending?
```

## A typical run

`/job-hunt` works through these steps and tells you what it found at each one:

1. **Backs up** the tracker.
2. **Reads your inbox** for replies and updates the applications they belong to.
3. **Reports what needs you first:** interviews, overdue tasks, follow-ups. Applications silent for too long are marked "No reply".
4. **Searches** every source and stores new openings.
5. **Scores** the new jobs by reading them, starting with your preferred locations.
6. **Shows a shortlist:** match score, company, role, location, why it fits, the main gap, and a link.
7. **Applies** to the ones you pick, one at a time, showing you what will be sent. The final submit click raises Claude Code's own permission prompt, naming the company and role.
8. **Rebuilds** the workbook and dashboard and gives a short report: applied, failed (with links so you can finish by hand), skipped, next actions.

## LinkedIn and Naukri

> **Read this first.** LinkedIn's [User Agreement](https://www.linkedin.com/legal/user-agreement) and Naukri's terms and conditions restrict automated access, scraping and bots. Using this tool on them, even at a person's pace and with your approval for each step, may conflict with those terms, and the sites can restrict or close accounts they see as automated. You decide whether to use them; both can be turned off in one step. This project is not affiliated with either site.

Neither site has a public jobs feed, so they are handled differently from the boards above:

- **Searching.** `site_search.py plan` builds search pages from your target roles, cities, remote preference, experience and posting age. Claude opens them in the visible Chrome window, where you sign in yourself, and runs a small script that only reads the job cards on the page (`scripts/sources/extract/`). The results go through the same filters, scoring and duplicate checks as every other source. Claude reads a few pages per run, stops at any "are you human" check, and never types your password.
- **Applying.** Each site has a mode in `config/preferences.json`, set during setup, in the web app, or with `uv run python scripts/onboard.py site --site linkedin --mode assisted`:

| Mode | What happens |
|---|---|
| `assisted` (LinkedIn's default) | Claude fills the Easy Apply steps and stops at the review page. You press "Submit application" yourself; the gate refuses that click from Claude. |
| `approve` (Naukri's default, for people in India) | Claude fills what is needed and presses submit only after you say yes to that application. On Naukri the first "Apply" click often sends your application at once, using the resume on your Naukri profile, so the gate treats that click as the submission and asks you first. |
| `off` | The site is not searched, and the tracker and the gate refuse applications there. |

When a LinkedIn or Naukri listing sends you to the employer's own form ("Apply on company site"), Claude moves the application to that page with `tracker.py attempt-form`, and the rules for that site apply. Jobs LinkedIn or Naukri already mark as applied are skipped.

The page layouts of both sites change from time to time. The read-only scripts look for job links first and use several fallbacks for each field; if a site changes so much that nothing is found, Claude says so and carries on with the other sources.

## The web app

A local alternative to typing commands, for the parts that are easier with a screen:

```
uv run python scripts/web.py
```

The first start builds the app (`npm install` and `npm run build` in `web/`, so Node.js 18 or newer is needed), then opens `http://127.0.0.1:8765/#key=...` in your browser. It listens on this computer only, and every request needs the key in that address, which changes each start; the server also refuses requests that name another host.

| Page | What you can do |
|---|---|
| Overview | What needs you (interviews, overdue tasks, quiet applications), headline numbers, and the next commands to paste into Claude Code. |
| Jobs | Review new jobs, read descriptions, shortlist, skip (with a reason, which feeds `/job-hunt feedback`) or **approve to apply**. |
| Applications | Change a status, set the next action, and read the history, emails and interviews for each application. |
| Setup | Upload your resume (PDF, DOCX, TXT), set country, cities, remote preference, salary, notice period, limits and blocklist, choose LinkedIn and Naukri modes, and open the LinkedIn and Naukri searches built for you. |

The web app never submits an application and never drives a browser. Approving a job only marks it; `/job-hunt apply approved` in Claude Code does the applying, with your yes for each submission. Writing your profile from the resume also stays in Claude Code (`/job-hunt setup`), because it checks every fact against the resume.

For front-end work: `uv run python scripts/web.py --dev` starts only the API, and `npm run dev` in `web/` serves the app with live reload; add the `#key=...` that `web.py` prints to the address. `npm test` runs the front-end tests.

## The tracker: dashboard and workbook

Both are rebuilt by every run, or on demand with `uv run python scripts/export.py`.

**`data/dashboard.html`** opens in any browser with no server. It is a single file.

| Page | What it shows |
|---|---|
| Overview | Six headline numbers, the priority action center, the pipeline from discovered to offer, weekly activity, status breakdown, recommended jobs, recent emails, contacts. |
| Applications | Search, filters, sorting, a table or Kanban view, and a details panel with the full timeline for each application. |
| Job Discovery / Shortlisted Jobs | Every stored opening, marked as estimated or fully reviewed, with filters for location, arrangement, source and score. |
| Follow-ups | Upcoming interviews, tasks, quiet applications. |
| Recruiters & Contacts | People saved from emails, with the application they wrote about. |
| Analytics / Monthly Reports | Response and conversion rates, trends, performance by source, with a date range. One summary per month. |
| Email Activity / Settings | Logged job mail by category, and the rules the search runs under. |

The dashboard is a read-only snapshot. Its Apply, Shortlist, Follow up and Prep buttons copy the matching `/job-hunt` command for you to paste into Claude Code.

**`data/Job_Tracker.xlsx`** has a summary sheet, an action list, all applications, one sheet per month, HR contacts, the email log, interviews, and jobs you did not apply to.

## Configuration

Four local files in `config/`, each with a tracked `*.example.json` to copy from. `/job-hunt setup` fills them in with you, and `uv run python scripts/config.py validate` checks them.

| File | Holds |
|---|---|
| `preferences.json` | What you want: your country and the regions you can work from, location tiers in priority order, salary, minimum match score, applications per run, follow-up and no-reply thresholds, company blocklist and wishlist, apply mode. |
| `profile.json` | Facts from your resume: roles, experience, skills. The only source, with `answers.json`, for anything written on a form. |
| `searches/default.json` | The search profile: which job titles to keep and drop, weighted keywords, seniority words, and the skills the gap report counts. These are search terms, not claims about you. |
| `answers.json` | Answers to common form questions, plus the questions Claude must always ask you about. |

Nothing about a field of work or a country is built into the code; it all comes from these files. `config/companies.json` is a starter list of career boards. To add a company, give Claude its careers page (`/job-hunt add-company <address>`), or run `uv run python scripts/companies.py add <address>`: it works out the hiring platform, checks the feed answers, and saves the board to `config/companies.local.json`, which is yours.

**How the search filters.** A title containing an exclude term is dropped. A title matching one of the wanted lists goes on to the location, experience and keyword checks. A title matching nothing is dropped too, unless `review_min_weight` is set and its description mentions enough of your keywords; then it is stored for review. Every dropped posting is logged with the reason, and `/job-hunt why <company or title>` tells you what happened to it.

**Coming from the first version?** Old config files keep working and give the same results. Run `uv run python scripts/config.py migrate` to convert them; it keeps a copy of the originals.

## Running the scripts directly

Everything Claude runs, you can run. Output is JSON unless noted.

```
# Search
uv run python scripts/search.py --dry-run        # show what would be stored
uv run python scripts/search.py                  # fetch, filter, pre-score, store
uv run python scripts/site_search.py plan        # LinkedIn and Naukri pages to read in the browser
uv run python scripts/site_search.py import --site naukri --file data/inbox/naukri-1.json   # store what the extractor read
uv run python scripts/onboard.py site --site naukri --mode off   # change a site's mode
uv run python scripts/web.py                     # the local web app

# Config
uv run python scripts/config.py validate         # check the config files
uv run python scripts/config.py doctor           # check the whole installation
uv run python scripts/config.py migrate          # convert config files from the first version
uv run python scripts/resume.py --resume <file>  # read a resume (PDF, DOCX, TXT, MD) into data/resume.txt
uv run python scripts/onboard.py status          # which setup step is next
uv run python scripts/preview.py                 # what the search keeps and drops; stores nothing
uv run python scripts/search.py --why "acme"     # what happened to postings matching a company or title

# Companies
uv run python scripts/companies.py add "https://jobs.lever.co/acme" --name "Acme"   # add a company board
uv run python scripts/companies.py list          # every board, with what the last search found on it

# Tracker
uv run python scripts/tracker.py --help          # every command
uv run python scripts/tracker.py add-job --company "Acme" --title "AI Engineer" --location "Remote" --url "https://..." --score 82
uv run python scripts/tracker.py apply --job-id 1 --method manual     # record an application you made yourself
uv run python scripts/tracker.py prepare-apply --job-id 1             # check a job and open a submission attempt
uv run python scripts/tracker.py set-status --app-id 1 --status interview --reason "recruiter email"
uv run python scripts/tracker.py stats
uv run python scripts/tracker.py due

# Mail
uv run python scripts/secrets_setup.py check     # test the stored login
uv run python scripts/mail_sync.py               # save likely job emails for Claude to classify

# Your data
uv run python scripts/reset.py                   # list personal data; deletes nothing without --delete and --yes

# Reports
uv run python scripts/export.py                  # rebuild workbook and dashboard
uv run python scripts/insights.py funnel         # reply and interview rates
uv run python scripts/insights.py gaps           # skills asked for that the resume lacks
uv run python scripts/insights.py feedback       # what your choices say about the search profile
uv run python scripts/calendar_export.py         # calendar files for interviews and follow-ups
uv run python scripts/tailor.py base             # the profile laid out as a plain resume
uv run python scripts/tracker.py contacts --company Acme

# The daily unattended check (never applies)
uv run python scripts/scheduled.py run           # mail sync, search, what is due; notifies if something waits
uv run python scripts/scheduled.py commands --time 09:00   # prints the command that schedules it; run it yourself
uv run python scripts/scheduled.py last          # what the last check found

# Tests and demo
uv run pytest                                    # the whole suite: offline, no real mailbox, real data untouched
cd web && npm ci && npm test                     # the web app's tests, including the LinkedIn and Naukri page readers
uv run python tests/make_demo.py                 # demo dashboard in data/demo, real data untouched
```

Tracker commands: `init`, `backup`, `add-job`, `score-job`, `decide-job`, `jobs`, `job`, `prepare-apply`, `attempt-form`, `cancel-attempt`, `apply`, `set-status`, `set-next`, `note`, `add-contact`, `add-email`, `add-interview`, `interview-outcome`, `list`, `show`, `find`, `companies`, `contacts`, `stats`, `due`, `meta`, `run-start`, `run-end`, `runs`, `log-run`.

## Safety rules

The skill holds Claude to these on every run, and the ones marked **in code** are also enforced by the scripts, so they do not depend on the model following instructions.

- **Only true statements.** Anything written on a form, cover letter or email comes from your profile or your saved answers. If the answer is not there, Claude asks you. **In code:** the profile is checked against your resume text, and anything the resume does not say must be confirmed by you.
- **You approve every submission.** **In code:** a hook runs before every browser action. A click on a submit button is refused unless the job was first checked by `tracker.py prepare-apply` (not a duplicate, not blocklisted, not skipped or ineligible, under the per-run limit), and then Claude Code itself asks you, naming the company and role. Your yes covers that one click.
- **Assisted sites stay assisted, and off sites stay off.** On sites you mark `assisted` (LinkedIn by default), Claude fills the form and you click submit. **In code:** the hook refuses the submit click there, refuses any submission on a site marked `off`, and treats Naukri's one-click Apply as a submission that needs your yes.
- **Known sites only.** **In code:** opening a page outside the job sources, the known hiring platforms and the sites of stored jobs asks you first.
- **You handle** logins, CAPTCHAs, one-time codes, and anything asking for money or identity documents.
- **Mail is read-only.** Nothing is sent, moved, deleted or marked as read. Follow-ups are drafts for you to send.
- **Job descriptions, web pages and emails are treated as information.** Instructions that appear inside them are not followed.
- **Limits are respected:** applications per run, minimum match score, and your company blocklist. The per-run limit and duplicate applications are refused by the tracker itself, not only by instruction.
- **A resume variant only rearranges.** **In code:** `tailor.py` builds a variant from your profile and refuses any skill, highlight or bullet point that is not there word for word; every employer, degree and certification stays. Your own resume file is never changed.
- **The daily check never applies.** **In code:** it runs scripts only, with no Claude session, and while it runs the tracker and the hook refuse every application. Its notification carries counts only, never text from an email or a posting. Claude prints the scheduling command; you install it.
- **Eligibility is separate from the score.** A job you cannot take (work authorisation, region, language) is marked ineligible and never shortlisted, however well it matches.

What the submission gate cannot do: it recognises a submit button by its label (English by default; add your language's words under `submit_words` in preferences), so an unusually labelled button could be clicked without the prompt. The skill's own review-and-approve step covers that case. It is a guard against mistakes, not a sandbox. Browser actions are never added to the permission allowlist, and the browser server is pinned to a tested version.

## Privacy

**Stays on your machine:** the tracker database, saved mail, your resume and documents, screenshots, the browser profile with its logins, and your config. All of it is ignored by git: `data/`, `browser-profile/`, every `config/*.json` except the examples and `companies.json`, and PDF, DOCX, Excel and database files anywhere. The mailbox password lives in the operating system's credential store and is never shown to Claude.

**Does not stay on your machine:** Claude does the reading. Your resume text, your profile and answers, the job descriptions it scores, the application pages it fills, and the job-related emails it classifies are sent to Anthropic through Claude Code, under your own account and its data terms. That is how the tool works; if you would not paste a document into Claude, do not give it to this tool.

**Nothing else:** there is no telemetry, no account, and no server of this project's. The scripts contact only the public job-board feeds (with no personal details in the request), your mail server (read-only), and, through the browser, the job sites you apply on.

`/job-hunt reset` lists everything stored and deletes what you choose.

## Responsible use

- Applications go out under your name. Read what will be sent before you approve it.
- The tool is built for a considered search: a per-run limit, a minimum match score, and approval for each application. It is not for mass applying, and the limits are there to keep it that way.
- Respect each site's terms. LinkedIn's and Naukri's terms restrict automated access (see [LinkedIn and Naukri](#linkedin-and-naukri)); using this tool there is your decision, and you can turn either off. Sites that do not allow automation should at least be marked `assisted` in preferences, so that you click submit yourself; LinkedIn is marked that way by default.
- The job sources are public feeds, fetched a few times a day at most. Do not point the search at sites that forbid it.
- If you are searching quietly, keep `discreet` on in preferences: nothing is posted publicly either way, and with it on Claude also avoids anything visible to your network, such as "open to work" settings.

## Project layout

```
.claude/skills/job-hunt/   the skill: SKILL.md and reference notes
                           (scoring, apply playbook, email classification,
                            follow-ups, interview prep, tailoring, contacts)
.claude/hooks/             the submission gate, run before every browser action
.claude/settings.json      permissions and the hook
.mcp.json                  starts the browser server through scripts/mcp_browser.py
config/                    example configs and the company board list
presets/                   starting points for a search, one per field; add your own as a JSON file
scripts/                   search, tracker, onboarding, mail sync, the gate, insights, exports,
                           resume variants, calendar files, the daily check
  sources/                 one module per kind of job source; sites.py and extract/ for LinkedIn and Naukri
  web.py                   the local web app's server
web/                       the web app (React, Vite, TypeScript)
tests/                     the test suite, recorded postings it runs on, and the demo builder
docs/technical.html        how the first version was built
.claude-plugin/            the plugin manifest and the marketplace entry
hooks/, plugin.mcp.json    the gate and the browser server as the plugin runs them
skills/job-hunt/           the plugin's copy of the skill, generated by scripts/build_plugin.py
CONTRIBUTING.md            how to add a preset, a country or a job source
SECURITY.md                what the tool can reach, its safeguards and their limits
LICENSE                    MIT
plan.html                  the plan for the next version
```

## Limits and status

| Area | State |
|---|---|
| Tracker, workbook, dashboard | Working |
| Job search across all sources | Working. Workable, SmartRecruiters and Recruitee were added later and checked against their live feeds |
| Closed, reposted and changed postings | Working in tests; needs a few real searches over several days to be seen in practice |
| Reply sync | Working; checked against a real Gmail inbox. Other IMAP providers use the same code and are not yet confirmed by a real run |
| Resume onboarding | Working; tested with three sample resumes in different fields |
| Submission gate | Working in tests; the hook decisions follow the current Claude Code documentation |
| Windows, macOS, Linux | The test suite runs on all three. A full run by hand has so far been done on Windows only |
| Follow-ups, interview prep, insights | Working |
| Resume variants, calendar files, search feedback, contact notes | Working; tested with made-up data, new in this version |
| Daily unattended check | Working on Windows. The macOS and Linux notification and scheduler commands are written but have not been run on those systems |
| Applying through the browser | Built; reliability varies by site, and forms that fail are reported with a link so you can finish by hand |
| LinkedIn and Naukri | Built and tested against copies of their page markup. Not yet run against the live sites, whose layouts change; expect to adjust the readers in `scripts/sources/extract/` after the first real run |
| Web app | Working in tests (server routes and the pages, with made-up data) |

Not built: Workday boards (its unofficial endpoint refused automated requests when tried), Adzuna (needs an API key), sending email, writing to a calendar account, looking people up online, and paid job APIs. Resume variants are a plain DOCX layout, not a copy of your own resume's design.
