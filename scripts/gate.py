"""The submission gate: decides, before each browser action, whether it may go ahead.

Claude Code runs .claude/hooks/submit_gate.py before every tool call to the browser server.
That hook calls decide() here, which answers one of:

    None      nothing to say; the normal permission flow applies
    "deny"    the action is refused and Claude is told why
    "ask"     Claude Code shows its own permission prompt to the user

Rules:
  * A click on a submit control with no prepared attempt (tracker.py prepare-apply) is denied.
  * With a prepared attempt, a submit click raises a prompt naming the company and role.
    The approval is given to Claude Code, not to the model, and covers that one click.
  * On a site marked "assisted" in preferences the submit click is always denied: the user
    clicks it themselves. A site marked "off" is not used at all, so it is denied too.
  * On sites where one "Apply" click sends the application (Naukri), that click is treated as
    the submit click, unless its label says it only leads to the company's own site.
  * Opening a page outside the known job sites raises a prompt.

What this cannot do: it reads the description of the element being clicked, so a submit
button with an unusual label can pass without the prompt. The approval step in the skill
remains for that case. It is a safeguard against mistakes, not a sandbox.
"""
from __future__ import annotations

import json
import re
import sys
from urllib.parse import urlsplit

import config
import db

# Mail systems and sites that applicant tracking systems and job boards use.
ATS_DOMAINS = [
    "greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "myworkday.com", "workday.com",
    "myworkdayjobs.com", "successfactors.com", "successfactors.eu", "icims.com", "smartrecruiters.com",
    "taleo.net", "jobvite.com", "workable.com", "workablemail.com", "recruitee.com", "teamtailor.com",
    "bamboohr.com", "zohorecruit.com", "darwinbox.in", "keka.com", "freshteam.com", "turbohire.co",
    "naukri.com", "linkedin.com", "instahyre.com", "wellfound.com", "hirist.tech", "hirist.com",
    "cutshort.io", "iimjobs.com", "indeed.com", "foundit.in", "hackerrank.com", "hackerearth.com",
    "codility.com", "codesignal.com", "calendly.com",
]
SOURCE_DOMAINS = ["remotive.com", "remoteok.com", "arbeitnow.com", "himalayas.app", "jobicy.com",
                  "personio.de", "personio.com", "breezy.hr", "rippling.com", "gem.com", "pinpointhq.com",
                  "glassdoor.com", "xing.com", "stepstone.de", "seek.com.au", "reed.co.uk", "welcometothejungle.com"]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")

SITE_MODES = config.SITE_MODES     # assisted | approve | off, explained in config.py
# Sites where the first "Apply" click is the whole application: the site sends the user's
# stored profile at once. Those clicks need the same approval as a submit button.
ONE_CLICK_APPLY = ["naukri.com"]
# "Apply on company site" and the like only lead elsewhere; they send nothing.
EXTERNAL_APPLY = re.compile(r"company('?s)? (career )?(site|website|page)|\bexternal\b|\bon company\b", re.I)

# The final button of an application form.
SUBMIT = re.compile(
    r"\bsubmit\b|\bsend (my |your |the )?application\b|\b(complete|finish|confirm|file) (my |your |the )?application\b|"
    r"\bapply and (send|submit)\b|\bconfirm and (send|submit)\b", re.I)
# A button that usually opens the form, and sometimes is the form's last button.
APPLY = re.compile(r"\bapply\b|\bi'?m interested\b", re.I)
NOT_APPLY = re.compile(r"\bapply (the |these |this |all |selected )?(filters?|changes|coupon|code|settings|sort)\b|"
                       r"\bapplied\b|\bhow to apply\b", re.I)
# Page scripts that can submit or send without a click the gate can read.
ACTING_CODE = re.compile(r"submit|\.click\s*\(|\.press\s*\(|\.tap\s*\(|dispatchEvent|fetch\s*\(|XMLHttpRequest|"
                         r"sendBeacon|\.goto\s*\(|location\s*(\.href)?\s*=|\.fill\s*\(|\.check\s*\(|setInputFiles", re.I)
OPAQUE_TARGET = re.compile(r"^(e|ref=|f\d+e)?\d+$", re.I)


def host_of(url: str | None) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _within(host: str, domain: str) -> bool:
    domain = domain.lower().strip().lstrip(".")
    return bool(domain) and (host == domain or host.endswith("." + domain))


def site_of(prefs: dict, host: str) -> tuple[str, str] | None:
    """(site name, mode) of the site in preferences that this host belongs to, if any."""
    for site, mode in (prefs.get("sites") or {}).items():
        if site and host and (_within(host, site) or site.lower() in host.split(".")):
            return site, mode
    return None


def assisted_site(prefs: dict, host: str) -> str | None:
    """The name of the 'assisted' site this host belongs to, if any."""
    found = site_of(prefs, host)
    return found[0] if found and found[1] == "assisted" else None


def off_site(prefs: dict, host: str) -> str | None:
    """The name of a site the user turned off ("off" in preferences) that this host belongs to."""
    found = site_of(prefs, host)
    return found[0] if found and found[1] == "off" else None


def one_click_apply(host: str) -> bool:
    return any(_within(host, d) for d in ONE_CLICK_APPLY)


def approved(host: str, prefs: dict, con) -> bool:
    """Whether a host is a job site this installation knows: a source, a hiring platform,
    a site named in preferences, or the site of a job in the tracker."""
    if not host or host in LOCAL_HOSTS:
        return True
    listed = [*ATS_DOMAINS, *SOURCE_DOMAINS, *(prefs.get("approved_domains") or [])]
    if any(_within(host, d) for d in listed):
        return True
    if any(site.lower() in host.split(".") or _within(host, site) for site in (prefs.get("sites") or {})):
        return True
    for (url,) in con.execute("SELECT DISTINCT url FROM jobs WHERE url IS NOT NULL"):
        known = host_of(url)
        if known and (host == known or _within(host, known)):
            return True
    return False


def tool(name: str) -> str:
    """'mcp__playwright__browser_click' -> 'browser_click'."""
    return name.rsplit("__", 1)[-1] if name.startswith("mcp__") else name


def _label(tool_input: dict) -> str:
    target = str(tool_input.get("target") or tool_input.get("ref") or "")
    words = str(tool_input.get("element") or "")
    return f"{words} {'' if OPAQUE_TARGET.match(target.strip()) else target}".strip()


def kind_of_click(label: str, extra_words: list[str]) -> str | None:
    """'submit', 'apply' or None for a control with this description."""
    if SUBMIT.search(label) or any(w.strip() and w.strip().lower() in label.lower() for w in extra_words):
        return "submit"
    if APPLY.search(label) and not NOT_APPLY.search(label):
        return "apply"
    return None


def _submit_decision(con, prefs: dict, attempt, what: str) -> tuple[str, str]:
    """The answer for an action that would send an application."""
    run = con.execute("SELECT type FROM runs WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()
    if run and run["type"] == "scheduled":
        return "deny", "A scheduled run never submits an application."
    if attempt is None:
        return "deny", (f"Blocked: {what} would submit something, and no application has been prepared. "
                        "Run `tracker.py prepare-apply --job-id N` first; it checks the job and opens an attempt. "
                        "If this is not an application form, tell the user what you were trying to do.")
    host = attempt["domain"] or host_of(attempt["url"])
    off = off_site(prefs, host)
    if off:
        return "deny", f"{off} is turned off in preferences: nothing is applied there."
    site = assisted_site(prefs, host)
    if site:
        return "deny", (f"{site} is an assisted site: the user clicks the final button themselves. "
                        "Tell them the form is ready to check and submit.")
    con.execute("UPDATE submission_attempts SET prompted_at = ?, prompts = prompts + 1 WHERE id = ?",
                (db.now(), attempt["id"]))
    con.commit()
    return "ask", (f"Submit the application to {attempt['company']} for \"{attempt['title']}\"? "
                   f"({what}; attempt {attempt['id']})")


def decide(tool_name: str, tool_input: dict, con=None) -> tuple[str, str] | None:
    """(decision, reason) for a browser tool call, or None to leave it to the normal flow."""
    name = tool(tool_name)
    if not name.startswith("browser_"):
        return None
    tool_input = tool_input or {}
    own = con is None
    con = con or db.connect()
    try:
        prefs = config.load_optional().prefs
        attempt = db.live_attempt(con)

        if name in ("browser_navigate", "browser_tabs"):
            url = str(tool_input.get("url") or "")
            if not url or url == "about:blank":
                return None
            scheme = urlsplit(url).scheme.lower() if "://" in url or url.startswith(("javascript:", "data:", "file:")) else "https"
            if scheme not in ("http", "https"):
                return "deny", f"Blocked: only web pages can be opened, not {scheme}: addresses."
            host = host_of(url if "://" in url else "https://" + url)
            if not approved(host, prefs, con):
                return "ask", (f"Open {host}? It is not a job site this tool knows, and no stored job is on it. "
                               "Add it to approved_domains in preferences to stop being asked.")
            return None

        if name == "browser_click":
            label = _label(tool_input)
            if not label:
                if attempt is None:
                    return None
                return "deny", ("Blocked while an application is prepared: this click has no description. Repeat it "
                                "with `element` set to the control's visible label, so the submit check can read it.")
            kind = kind_of_click(label, prefs.get("submit_words") or [])
            if kind == "apply" and attempt is not None and EXTERNAL_APPLY.search(label):
                return None                    # leads to the company's own form; sends nothing
            if (kind == "apply" and attempt is not None
                    and one_click_apply(attempt["domain"] or host_of(attempt["url"]))):
                # one click on this site sends the stored profile as the application
                return _submit_decision(con, prefs, attempt, f'a click on "{label[:80]}", which applies at once')
            if kind == "apply" and attempt is not None and not attempt["opened_at"]:
                # the first "Apply" click opens the form; any later one may be the form's last button
                con.execute("UPDATE submission_attempts SET opened_at = ? WHERE id = ?", (db.now(), attempt["id"]))
                con.commit()
                return None
            if kind:
                return _submit_decision(con, prefs, attempt, f'a click on "{label[:80]}"')
            return None

        if name == "browser_press_key":
            if str(tool_input.get("key") or "").lower() in ("enter", "numpadenter", "return") and attempt is not None:
                return _submit_decision(con, prefs, attempt, "pressing Enter")
            return None

        if name == "browser_type":
            if tool_input.get("submit") and attempt is not None:
                return _submit_decision(con, prefs, attempt, "typing and pressing Enter")
            return None

        if name in ("browser_evaluate", "browser_run_code_unsafe", "browser_run_code"):
            code = str(tool_input.get("function") or tool_input.get("code") or "")
            if tool_input.get("filename") and name != "browser_evaluate":
                return "ask", "Run browser code from a file? The gate cannot read what it does."
            if ACTING_CODE.search(code):
                return _submit_decision(con, prefs, attempt, "page code that clicks, fills, submits or sends")
            return None
        return None
    finally:
        if own:
            con.close()


FAIL_CLOSED = ("browser_click", "browser_press_key", "browser_type", "browser_evaluate", "browser_run_code_unsafe",
               "browser_run_code", "browser_navigate")


def hook(stdin_text: str) -> dict | None:
    """What the PreToolUse hook prints: a decision in Claude Code's format, or None for no opinion."""
    try:
        event = json.loads(stdin_text or "{}")
    except ValueError:
        event = {}
    name = str(event.get("tool_name") or "")
    try:
        answer = decide(name, event.get("tool_input") or {})
    except Exception as e:           # a broken gate must not wave a submit click through
        if tool(name) not in FAIL_CLOSED:
            return None
        answer = ("deny", f"The submission gate failed ({type(e).__name__}: {e}). "
                          "Run `uv run python scripts/config.py doctor` and fix what it reports.")
    if answer is None:
        return None
    decision, reason = answer
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def main() -> int:
    out = hook(sys.stdin.read())
    if out is not None:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
