# Contacts and referral notes

`tracker.py contacts --company "<name>"` lists the people already known at a company (from the user's own mail and what they have told you), the applications there and the open jobs there. Nothing is looked up online by that command.

## Finding someone new

Looking for a person is the user's job. Do not open LinkedIn or any other site to search for employees, do not collect names or addresses from web pages, and do not guess email addresses. What you can do:

- Say who would be useful to reach: the recruiter named in the posting, the hiring manager's likely title, or a former colleague. Ask whether the user knows anyone there.
- When the user gives a name and how they know the person, save it: `tracker.py add-contact --email ... --name ... --company ... --role ... --notes "how they know them"`.
- When `discreet` is true in preferences, never suggest contacting anyone at the user's current company.

## Drafting the note

Drafts only. The user sends it themselves; nothing is sent from their mailbox or any site.

1. Pick the role (`open_jobs` or an application) and the person.
2. Write under 100 words: how the user knows them or why they are writing, the role with its link, two facts from `profile.json` that match what the job asks for, and one clear request (a referral, a short call, or who to talk to). No flattery, no pressure. Only true statements.
3. Save to `data/documents/contact-<company>-<name>.txt` with the recipient and a subject line at the top, and show it.
4. Record it: `tracker.py set-next --app-id N --action "Send note to <name>" --due <today>` if there is an application, otherwise tell the user where the draft is.
