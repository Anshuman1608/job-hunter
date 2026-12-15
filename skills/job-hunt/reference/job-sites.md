# LinkedIn and Naukri

How to search LinkedIn and Naukri and apply through them. Neither site is fetched by a script: both are read in the user's own browser window (the `playwright` MCP server, with the persistent profile in `browser-profile/`), where the user signs in themselves.

**Their terms.** LinkedIn's user agreement and Naukri's terms both restrict automated access. Tell the user this once when they turn a site on, and keep use light: a few search pages per run, applications one at a time with the user approving each, and nothing at all while a site shows a check that asks whether you are human. The user can turn a site off at any time with `onboard.py site --site <site> --mode off`.

## Site modes

`sites` in `config/preferences.json` holds one mode per site. Change it with `uv run --project "${CLAUDE_PLUGIN_ROOT}" python "${CLAUDE_PLUGIN_ROOT}/scripts/onboard.py" site --site linkedin --mode assisted`, or on the web app's Setup page.

| Mode | Searching | Applying |
|---|---|---|
| `assisted` (LinkedIn's default) | Yes | You fill the form; the user presses the final submit button. The gate refuses that click from you. |
| `approve` (Naukri's default, for people in India) | Yes | You fill the form and press submit only after the user approves this application; Claude Code asks them at the click. |
| `off` | No | `prepare-apply` and the gate refuse the site. |

Naukri is offered by default only when the user's home country is India. Respect the user's choice of modes; do not suggest `approve` for LinkedIn.

## Searching

1. `uv run --project "${CLAUDE_PLUGIN_ROOT}" python "${CLAUDE_PLUGIN_ROOT}/scripts/site_search.py" plan` lists, for each enabled site, the search pages to open (built from the profile's target roles and the location tiers), the extractor to run, and where to save what it returns. `--site naukri` limits it to one site; `--easy-apply` limits LinkedIn to Easy Apply jobs.
2. For each page, in order:
   - `browser_navigate` to the address. If the site asks the user to sign in, ask them to sign in in the open window, then continue. Never type a password or a one-time code.
   - If the page shows a CAPTCHA or any "verify you are human" check, stop searching that site for this run and tell the user.
   - Run the extractor with `browser_evaluate`, passing the file's text exactly as it is (`site_search.py extractor --site linkedin` prints it). It only reads the page.
   - Write the returned list, unchanged, to the `save_cards_to` path from the plan.
   - `uv run --project "${CLAUDE_PLUGIN_ROOT}" python "${CLAUDE_PLUGIN_ROOT}/scripts/site_search.py" import --site <site> --file <that path>`. It applies the same title, location, age and blocklist filters as every other source, skips jobs the site says the user already applied to, and drops postings already in the tracker.
3. Search results carry only a snippet, so before scoring a stored LinkedIn or Naukri job, open its posting, run the `job` extractor (`site_search.py extractor --site <site> --kind job`), save the result and run `site_search.py describe --job-id N --file <path>`. Then score it as usual from the full description. If `describe` warns that the title differs or the job was already applied to, act on that before scoring.
4. Report the counts per site with the other sources.

The extractors read a page's job cards by their links (`/jobs/view/<id>` on LinkedIn, `job-listings-...-<id>` on Naukri), with several fallbacks for each field. If a site changes its layout and the import finds nothing on a page that clearly lists jobs, say so and carry on with the other sources; do not write your own page code to click or scroll.

## Applying

Follow [apply-playbook.md](apply-playbook.md) as for any job; `prepare-apply` returns the site's mode and what the submit click will do.

**LinkedIn Easy Apply.** Clicking "Easy Apply" opens a form of several steps; filling and moving through the steps (Next, Review) is normal form filling. The last button, "Submit application", is the submission. LinkedIn is `assisted` by default, so you stop at the review step, show the user every field, and they press "Submit application" themselves. After they say it went through, record it with `tracker.py apply --attempt-id A --method linkedin`.

**LinkedIn jobs that apply on the company's site.** The button reads "Apply" and opens the employer's own form in a new tab. That click is allowed. On the new page, run `tracker.py attempt-form --attempt-id A --url <the form's address>`: it moves the open attempt to the company's site, so the submit there is judged by that site's rules (Greenhouse, Workday and so on) rather than LinkedIn's. Then continue as for that site type.

**Naukri.** Naukri's "Apply" button on many postings submits the application at once, using the resume stored in the user's Naukri profile. So that first click is the submission: before it, show the user the job, the score and which resume Naukri will send (the one on their Naukri profile, not the file in `data/documents/`), and wait for their yes. Claude Code then asks again at the click. Naukri may then show a short questionnaire ("chatbot"): answer only from `profile.json` and `answers.json`, and ask the user about anything else. "Apply on company site" opens the employer's form; handle it with `attempt-form` as above. Record with `--method naukri`.

If a posting already shows "Applied", do not apply again. Ask the user: if they applied themselves, record it with `tracker.py apply --job-id N --method manual`; otherwise cancel the attempt and skip the job.

## Approved jobs

Jobs the user approves in the web app (or tells you to apply to) have the decision `approved`. `/job-hunt apply approved` works through `tracker.py jobs --decision approved`, best score first, up to `max_applications_per_run`, applying to each as above. The approval in the web app is the user choosing the job; each submission still needs their yes at the time.
