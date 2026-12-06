"""Read-only calendar lookup: PROPOSE candidate recording dates for an episode.

A calendar entry is evidence, never a fact. This module returns ranked candidates
{date, title, start, reason, mentions_guest}; the release intake shows them to the owner, who must confirm one
or give the date. Nothing here stores anything.

Guarantees (each pinned by tests/test_calendar_lookup.py):
- Read only. The only argv ever built or run is `calendar events list --params <json>` on the PRIMARY
  calendar (`gws_runner` refuses any other shape). No insert/update/delete/patch/move/import/quickAdd, and no
  `gws auth`.
- Private. The request asks only for summary, status, start, end and description; the result carries a
  redacted title and a short generated reason. Attendees, emails, meeting links, phone numbers, locations and
  the description text itself are never requested for output and never returned.
- Loud. A failed query is returned as `LookupResult.error` (redacted text); the caller shows it and still asks.

Known gws behaviour (RISK, owner action): every gws call refreshes `token_cache.json` in the config dir
(benign), and gws once DELETED an undecryptable `credentials.enc`. Back up the config dir
(default ~/.config/gws-gmail-ctindel, override with env SIB_CALENDAR_GWS_CONFIG) before relying on this.

Queries: the title search `q` for 'Software in Blue', 'SIB', the guest's full name and company, plus one
unfiltered listing of the window filtered locally. Window: [posting_date - 150 days, posting_date], dates in
America/New_York. Ranking: guest/company mentions first, then a show-term title match, then proximity to the
master file's date (the posting date when that is unknown).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from .release.redact import redact

CONFIG_ENV = "SIB_CALENDAR_GWS_CONFIG"
DEFAULT_CONFIG = "~/.config/gws-gmail-ctindel"
TZ = ZoneInfo("America/New_York")
WINDOW_DAYS = 150
MAX_CANDIDATES = 5
GWS_TIMEOUT_S = 30
SHOW_TERMS = ("Software in Blue", "SIB")
TITLE_WORDS = ("software in blue", "sib", "podcast", "recording")
FIELDS = "items(summary,status,start,end,description)"  # no attendees, links, locations, organizer
_PARAM_KEYS = {"calendarId", "timeMin", "timeMax", "q", "singleEvents", "orderBy", "maxResults", "fields"}

CalendarRunner = Callable[[list[str]], Any]


class CalendarLookupError(Exception):
    """gws could not be run, failed, or returned something unusable. The text is safe to show."""


@dataclass
class LookupResult:
    candidates: list[dict[str, Any]]
    error: Optional[str]
    window: tuple[date, date]


# ---- runner ---------------------------------------------------------------------------------------

def config_dir() -> Path:
    return Path(os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG).expanduser()


def _check_shape(argv: Any) -> None:
    ok = (isinstance(argv, list) and len(argv) == 5 and all(isinstance(a, str) for a in argv)
          and argv[:3] == ["calendar", "events", "list"] and argv[3] == "--params")
    if not ok:
        raise CalendarLookupError("refused: only `calendar events list --params <json>` may be run")


def gws_runner(config: Optional[Path] = None) -> CalendarRunner:
    """A runner that executes `gws <argv>` for one config dir, in a fresh temp cwd (gws writes stray files into
    its working directory), with only PATH, HOME and the config dir in the environment."""
    cfg = config if config is not None else config_dir()

    def run(argv: list[str]) -> Any:
        _check_shape(argv)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
               "GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(cfg)}
        try:
            with tempfile.TemporaryDirectory(prefix="gws-cal-") as scratch:
                proc = subprocess.run(["gws", *argv], capture_output=True, text=True, env=env, cwd=scratch,
                                      stdin=subprocess.DEVNULL, timeout=GWS_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise CalendarLookupError("gws calendar events list timed out") from e
        except OSError as e:
            raise CalendarLookupError(f"cannot run gws: {type(e).__name__}") from e
        if proc.returncode != 0:
            tail = redact((proc.stderr or proc.stdout).strip())[-300:]
            raise CalendarLookupError(f"gws calendar events list failed: {tail}")
        text = proc.stdout.strip()
        if not text:
            return {}
        try:
            return json.loads(text[text.index("{") if "{" in text else 0:])
        except ValueError as e:
            raise CalendarLookupError("gws calendar events list returned non-JSON output") from e

    return run


# ---- request --------------------------------------------------------------------------------------

def _clean_term(term: Optional[str]) -> Optional[str]:
    """A search term from owner-entered text: printable, single-spaced, at most 100 characters."""
    if not term:
        return None
    s = " ".join("".join(ch if ch.isprintable() else " " for ch in term).split())[:100]
    return s or None


def _argv(q: Optional[str], lo: date, hi: date) -> list[str]:
    params: dict[str, Any] = {
        "calendarId": "primary",
        "timeMin": datetime(lo.year, lo.month, lo.day, tzinfo=TZ).isoformat(),
        "timeMax": datetime.combine(hi + timedelta(days=1), datetime.min.time(), tzinfo=TZ).isoformat(),
        "singleEvents": True, "orderBy": "startTime", "maxResults": 250, "fields": FIELDS,
    }
    if q is not None:
        params["q"] = q
    assert set(params) <= _PARAM_KEYS
    return ["calendar", "events", "list", "--params", json.dumps(params)]


# ---- reading events -------------------------------------------------------------------------------

def _word(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.IGNORECASE)


_SCRUB = (
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "[removed]"),
    (re.compile(r"(?i)\b(?:https?://|www\.|tel:|mailto:)\S+"), "[removed]"),
    (re.compile(r"\+?\d[\d\s().-]{6,}\d"), "[removed]"),
)


def _scrub(text: str) -> str:
    for rx, rep in _SCRUB:
        text = rx.sub(rep, text)
    return " ".join(text.split())[:120]


def _start(event: dict[str, Any]) -> Optional[tuple[date, str]]:
    """(New York date, the raw start text) or None when the event has no readable start."""
    raw = event.get("start")
    if not isinstance(raw, dict):
        return None
    if isinstance(raw.get("date"), str):  # all-day: the date is already local
        try:
            return date.fromisoformat(raw["date"]), raw["date"]
        except ValueError:
            return None
    text = raw.get("dateTime")
    if not isinstance(text, str):
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).date(), text


@dataclass
class _Hit:
    when: date
    start: str
    title: str
    guest: bool = False
    title_match: bool = False
    reasons: Optional[list[str]] = None


def _add(hits: dict[tuple[str, str], _Hit], event: Any, q: Optional[str], guest_terms: list[str],
         lo: date, hi: date) -> None:
    if not isinstance(event, dict) or event.get("status") == "cancelled":
        return
    parsed = _start(event)
    if parsed is None or not (lo <= parsed[0] <= hi):
        return
    title = event.get("summary") if isinstance(event.get("summary"), str) else ""
    desc = event.get("description") if isinstance(event.get("description"), str) else ""
    reasons: list[str] = []
    guest = False
    for term in guest_terms:
        where = ("the title" if _word(term).search(title) else "the description" if _word(term).search(desc) else None)
        if where:
            reasons.append(f"'{term}' is in {where}")
        elif q == term:
            reasons.append(f"calendar search for '{term}' matched it")
        else:
            continue
        guest = True
    title_hit = [w for w in TITLE_WORDS if _word(w).search(title)]
    if title_hit:
        reasons.append("title mentions " + ", ".join(f"'{w}'" for w in title_hit))
    if q in SHOW_TERMS and not title_hit:
        reasons.append(f"calendar search for '{q}' matched it")
    if not reasons:
        return
    key = (parsed[1], title)
    hit = hits.setdefault(key, _Hit(parsed[0], parsed[1], _scrub(title), reasons=[]))
    hit.guest |= guest
    hit.title_match |= bool(title_hit)
    for r in reasons:
        if r not in hit.reasons:  # type: ignore[operator]
            hit.reasons.append(r)  # type: ignore[union-attr]


def find_recording_candidates(*, guest_name: Optional[str], company: Optional[str], posting_date: date,
                              master_date: Optional[date], run: CalendarRunner) -> LookupResult:
    """Query the calendar through `run` and return ranked candidates. Never raises for a lookup failure."""
    lo, hi = posting_date - timedelta(days=WINDOW_DAYS), posting_date
    guest_terms = [t for t in (_clean_term(guest_name), _clean_term(company)) if t]
    queries: list[Optional[str]] = [*SHOW_TERMS, *guest_terms, None]
    hits: dict[tuple[str, str], _Hit] = {}
    failures: list[str] = []
    for q in queries:
        label = repr(q) if q else "window listing"
        try:
            payload = run(_argv(q, lo, hi))
            if not isinstance(payload, dict):
                raise CalendarLookupError("gws returned something that is not a JSON object")
            items = payload.get("items") or []
            if not isinstance(items, list):
                raise CalendarLookupError("gws returned items that are not a list")
        except CalendarLookupError as e:
            failures.append(f"{label}: {redact(str(e))[:200]}")
            continue
        except Exception as e:  # a runner bug must degrade to "ask the owner", not abort intake
            failures.append(f"{label}: {type(e).__name__}: {redact(str(e))[:200]}")
            continue
        for event in items:
            _add(hits, event, q, guest_terms, lo, hi)
    ref = master_date or posting_date
    ranked = sorted(hits.values(), key=lambda h: (not h.guest, not h.title_match, abs((h.when - ref).days), h.when))
    candidates = [{"date": h.when.isoformat(), "title": h.title, "start": h.start,
                   "reason": "; ".join(h.reasons or []), "mentions_guest": h.guest}
                  for h in ranked[:MAX_CANDIDATES]]
    error = None
    if failures:
        shown = "; ".join(failures[:3])
        error = (f"calendar lookup failed ({shown})" if len(failures) == len(queries)
                 else f"calendar lookup partly failed ({shown})")
    return LookupResult(candidates, error, (lo, hi))
