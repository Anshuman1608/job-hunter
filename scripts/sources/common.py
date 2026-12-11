"""Shared helpers for job sources: HTTP, HTML stripping, date parsing, the normalised job shape."""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import time
import urllib.error
import urllib.request

# Generic client identity; no personal details are ever sent to job sites.
HEADERS = {"User-Agent": "Mozilla/5.0 (job-search-script)", "Accept": "application/json"}
MAX_DESCRIPTION = 8000


def fetch_json(url: str, timeout: int = 30, retries: int = 2):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise last


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</(p|div|li|h[1-6]|ul|ol|tr)>|<br\s*/?>", re.I)
_WS = re.compile(r"[ \t\r\f\v]+")
_HIDDEN = re.compile(r"<(style|script|head)\b.*?</\1\s*>|<!--.*?-->", re.I | re.S)


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(text)          # some feeds send escaped HTML
    text = _HIDDEN.sub(" ", text)
    text = _BLOCK.sub("\n", text)
    text = _TAG.sub(" ", text)
    text = html.unescape(text)
    text = _WS.sub(" ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()[:MAX_DESCRIPTION]


def iso_date(value) -> str | None:
    """Accept ISO strings, RFC dates, epoch seconds or milliseconds. Returns YYYY-MM-DD."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            n = float(value)
            if n > 1e11:
                n /= 1000
            return dt.datetime.fromtimestamp(n, dt.timezone.utc).date().isoformat()
        s = str(value).strip()
        m = re.match(r"\d{4}-\d{2}-\d{2}", s)
        if m:
            return m.group(0)
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s).date().isoformat()
    except Exception:
        return None


def job(*, company, title, location, url, source, description="", remote=False,
        region="", posted=None, salary=None) -> dict:
    """The one shape every source returns.

    location: where the job is based, as the posting states it.
    region:   for remote jobs, where candidates may be based (e.g. "Worldwide", "USA only").
    """
    return {
        "company": (company or "").strip(),
        "title": (title or "").strip(),
        "location": (location or "").strip(),
        "remote": bool(remote),
        "region": (region or "").strip(),
        "url": (url or "").strip(),
        "source": source,
        "description": description or "",
        "posted": iso_date(posted),
        "salary": salary,
    }


class Postings(list):
    """What a fetch returns: the postings kept, plus what is known about the fetch itself.

    complete  True when every page was read, no detail request failed and nothing was cut
              off by a page limit. Only a complete fetch can show that a posting has gone.
    live      for a company board: the URL of every posting on it, kept or not.
    """

    def __init__(self, items=(), complete: bool = True, live=None):
        super().__init__(items)
        self.complete = complete
        self.live = set(live) if live is not None else None

    @property
    def total(self) -> int | None:
        return len(self.live) if self.live is not None else None


def salary_text(lo, hi, currency="", period="") -> str | None:
    if not lo and not hi:
        return None
    rng = f"{lo}-{hi}" if lo and hi and lo != hi else str(lo or hi)
    return " ".join(x for x in (currency or "", rng, f"per {period}" if period else "") if x).strip()
