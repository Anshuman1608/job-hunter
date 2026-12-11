"""Helpers shared by the tests and by record_fixture.py."""
from __future__ import annotations

import datetime as dt
import importlib
import io
import os
import json
import sys
import types
from concurrent.futures import Future
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = FIXTURES / "config"
POSTINGS = FIXTURES / "postings.jsonl"
GOLDEN = FIXTURES / "golden_v1.json"


def run_cli(module: str, *argv):
    """Run a script's main() in-process. Returns (exit code, parsed JSON or raw text)."""
    mod = importlib.import_module(module)
    buf = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
    old_argv, old_out = sys.argv, sys.stdout
    sys.argv, sys.stdout = [f"{module}.py", *map(str, argv)], buf
    try:
        try:
            code = mod.main()
        except SystemExit as e:
            code = e.code
    finally:
        sys.argv, sys.stdout = old_argv, old_out
    text = buf.buffer.getvalue().decode("utf-8")
    try:
        return code, json.loads(text)
    except ValueError:
        return code, text


def load_postings() -> tuple[dt.date, list[dict]]:
    """The recorded postings and the day they were recorded (used as 'today' in tests)."""
    lines = POSTINGS.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    return dt.date.fromisoformat(header["recorded_on"]), [json.loads(line) for line in lines[1:]]


class _SyncPool:
    """Runs submitted work at once, so results arrive in a fixed order."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def submit(self, fn, *args, **kwargs):
        fut = Future()
        try:
            fut.set_result(fn(*args, **kwargs))
        except Exception as e:  # the pipeline must see source failures as it would in a real run
            fut.set_exception(e)
        return fut


def fake_sources(postings: list[dict], failing: tuple[str, ...] = ()):
    """Stand-ins for the job-board and company-board fetchers, serving recorded postings."""
    by_source: dict[str, list[dict]] = {}
    for p in postings:
        by_source.setdefault(p["source"], []).append(p)

    def board(name):
        def fetch(**options):
            if name in failing:
                raise RuntimeError(f"{name} is down")
            return [dict(p) for p in by_source.get(name, [])]
        return fetch

    def company_board(kind):
        def fetch(token, display, keep):
            if kind in failing:
                raise RuntimeError(f"{kind} is down")
            out = []
            for p in by_source.get(kind, []):
                # mirror what each real fetcher passes to keep()
                args = (p["title"], p["location"], False, "") if kind == "greenhouse" else \
                       (p["title"], p["location"], p["remote"], p["region"])
                if keep(*args):
                    out.append(dict(p))
            return out
        return fetch

    boards = {n: board(n) for n in ("remotive", "remoteok", "arbeitnow", "himalayas", "jobicy")}
    ats = {k: company_board(k) for k in ("greenhouse", "lever", "ashby")}
    return boards, ats


def golden_view(added: list[dict], golden_added: list[dict]) -> list[dict]:
    """The stored jobs cut down to the fields the v1 result recorded, for comparison."""
    keys = golden_added[0].keys()
    return [{k: a[k] for k in keys} for a in added]


def run_search(postings: list[dict], today: dt.date, *argv, config: Path = CONFIG, failing: tuple[str, ...] = ()):
    """Run search.py's real main() over recorded postings. JOB_HUNTER_DATA must already be set.

    Returns (exit code, printed summary, every job the run stored or would store).
    """
    search = importlib.import_module("search")
    db = importlib.import_module("db")

    class FixedDate(dt.date):
        @classmethod
        def today(cls):
            return cls(today.year, today.month, today.day)

    os.environ["JOB_HUNTER_CONFIG"] = str(config)
    search.BOARDS, search.ATS = fake_sources(postings, failing)
    search.ThreadPoolExecutor = _SyncPool
    search.as_completed = lambda tasks: list(tasks)
    search.dt = types.SimpleNamespace(date=FixedDate, datetime=dt.datetime, timedelta=dt.timedelta)

    code, summary = run_cli("search", *argv)
    # the log holds the full list; its name has one-second resolution, so take the newest by write time
    logs = sorted((db.DATA / "logs").glob("search-*.json"), key=lambda f: f.stat().st_mtime_ns)
    added = json.loads(logs[-1].read_text(encoding="utf-8"))["top"] if logs and code == 0 else []
    return code, summary, added
