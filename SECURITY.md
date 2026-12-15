# Security

## Reporting a problem

Please report security problems privately, through GitHub's "Report a vulnerability" button on the repository's Security tab. Do not open a public issue for something that could put users' accounts or data at risk. You should hear back within a week.

Useful reports: a way to make the tool submit an application without the user's approval, a way for a job posting, web page or email to make Claude do something the user did not ask for, a leak of personal data into git or to a third party, or a way to read the stored mailbox password.

## What the tool can reach

| | Access |
|---|---|
| Your mailbox | Read-only over IMAP: the folder is opened read-only and messages are fetched with `BODY.PEEK`. It cannot send, delete, move or mark mail. |
| Mailbox password | Stored in the operating system's credential store by `scripts/secrets_setup.py`, typed by you at a hidden prompt. It is never written to a file and never shown to Claude. Use an app password, which you can revoke. |
| Browser | A dedicated Chrome profile in `browser-profile/`, separate from your everyday browser. Sites you log in to there stay logged in. Claude can act on those sites through the browser tools, within the limits below. |
| Files | The scripts read and write inside the project folder. Claude Code's own permission rules decide what else Claude may touch. |
| Network | The public job feeds, your mail server, and the sites opened in the browser. No telemetry. Text Claude reads (resume, postings, job mail) goes to Anthropic through Claude Code. |
| Web app | `scripts/web.py` listens on 127.0.0.1 only. Every API request needs a random key created at each start and passed in the page address; requests naming another host are refused, so other websites cannot reach it through your browser. It reads and writes the tracker and your config, stores an uploaded resume under `data/uploads/`, and never drives a browser or submits anything. |
| LinkedIn and Naukri | Read in the browser window above, signed in by you. The scripts in `scripts/sources/extract/` only read the page, and the gate would ask before any page code that clicks or submits. |

## Safeguards, and their limits

- **Submission gate.** A Claude Code hook (`.claude/hooks/submit_gate.py`, rules in `scripts/gate.py`) runs before every browser action. Submit clicks need an attempt opened by `tracker.py prepare-apply` and then a permission prompt answered by the user. The gate reads the label of the control being clicked; a submit button with an unusual label, or a label the model describes wrongly, can pass without the prompt. It is a safeguard against mistakes, not a security boundary against a determined attacker.
- **Known sites.** Opening a page outside the job sources, known hiring platforms and stored job sites asks the user first. Redirects inside a site are not checked.
- **Untrusted text.** Job descriptions, web pages, emails and the resume are treated as data. The skill tells Claude not to follow instructions found in them, and the code keeps their effect small: an email can change an application's status only through the tracker's rules, and nothing a page says can skip the gate. Prompt injection cannot be ruled out entirely for any tool of this kind; the limits above are what bound the damage.
- **Site modes.** Each of LinkedIn and Naukri is `assisted`, `approve` or `off` in preferences. The gate refuses the submit click on an `assisted` site, refuses any submission on an `off` site, and treats Naukri's one-click Apply, which sends at the first click, as a submission that needs the user's yes.
- **Pinned browser server.** `scripts/mcp_browser.py` names an exact version of `@playwright/mcp`.
- **Daily check.** `scripts/scheduled.py` runs the mail sync and the search with no Claude session, so no model reads untrusted text during it. It never applies: the tracker and the gate refuse while its run is open. The notification carries counts only and is passed to the operating system as data, not as a command. The scheduler entry is installed by the user, not by Claude.
- **Resume variants.** `scripts/tailor.py` accepts only text that is already in the profile, word for word, so a job description cannot put words into a resume.
- **No secrets in git.** `data/`, `browser-profile/` and personal config are ignored, and the tests fail if the browser tools are added to the allowlist.

## If something goes wrong

- Revoke the app password with your mail provider.
- Close Claude Code, then run `uv run python scripts/reset.py --delete browser --yes` to remove the browser profile and its logins.
- `uv run python scripts/reset.py` lists everything else that is stored.
