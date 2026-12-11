# Follow-ups and stale applications

`tracker.py due` returns four lists. Handle them in this order.

| List | Meaning | What to do |
|---|---|---|
| `upcoming_interviews` | Scheduled, no outcome yet | Remind the user; offer prep notes (interview-prep.md). After the date passes, ask how it went and record `interview-outcome`. |
| `next_actions` | Something the user or you promised to do | Show overdue ones first. When done, clear with `set-next --app-id N` (empty action). |
| `followups_due` | Waiting with no reply for `followup_after_days` in preferences | Draft a follow-up, below. |
| `ghost_candidates` | No reply for `ghosted_after_days` | `due --mark-ghosted` sets them to ghosted. A later reply still updates them normally. |

## Drafting a follow-up

Follow-ups are drafts for the user to send themselves. Nothing is sent from the user's mailbox.

1. `tracker.py show --app-id N` to see who, if anyone, has written about this application.
2. Decide whether a follow-up makes sense:
   - A named person has emailed: reply to them, in that thread.
   - Only automated mail, and a recruiter contact exists for the company: write to that contact.
   - No human contact at all: say so. A follow-up to a no-reply address is wasted; suggest finding the recruiter on LinkedIn instead, and leave that to the user.
   - Applied through an `assisted` site: suggest the site's own message feature.
3. Write it: under 90 words, the role and the date applied, one line on why the user fits (from the match notes), and a clear question about next steps. No apology, no pressure.
4. Save to `data/documents/followup-<app_id>-<company>.txt` with the recipient and subject line at the top, and show it.
5. Record it: `tracker.py note --app-id N --text "Follow-up drafted"` and `set-next --app-id N --action "Send follow-up" --due <today>`. When the user says it is sent, add a note with the date and clear the next action. One follow-up per application; a second only if the user asks.

A follow-up does not change the application's status, so the idle clock keeps running and the application still becomes ghosted on schedule if nothing comes back.
