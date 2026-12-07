"""Read-only calendar lookup: PROPOSE candidate recording dates for an episode.

A calendar entry is evidence, never a fact. This module returns ranked candidates
{date, title, start, reason, mentions_guest}; the release intake shows them to the owner, who must confirm one
or give the date. Nothing here stores anything.

Guarantees (each pinned by tests/test_calendar_lookup.py):
- Read only. The only argv ever built or run is `calendar events list --params <json>` on the PRIMARY
  calendar (`gws_runner` refuses any other shape). No insert/update/delete/patch/move/import/quickAdd, and no
  `gws auth`.
- Private. The request asks only for summary, status, start and end (no description: a Calendar search `q`
  matches descriptions server-side, but the text is never fetched). The result carries a scrubbed title
  (links, emails and numbers removed), a New York date, a minute-precision start and a generated reason.
  Attendees, meeting links, phone numbers and locations are never requested and never returned.
- Loud. A failed query is returned as `LookupResult.error` (scrubbed: tokens, config paths, home dir, emails
  removed, length capped); the caller shows it and still asks.
- Explicit. Nothing in this module runs by itself: `release lookup-recorded-on` is the only caller, and
  `release intake/advance/status` never run it (they read its cache).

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
FIELDS = "items(summary,status,start,end)"  # only what is used: no description, attendees, links, locations
_PARAM_KEYS = {"calendarId", "timeMin", "timeMax", "q", "singleEvents", "orderBy", "maxResults", "fields"}

CalendarRunner = Callable[[list[str]], Any]


_SECRET_PATTERNS = (
    (re.compile(r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}"), "<token>"),   # JWT
    (re.compile(r"ya29\.[\w.-]+"), "<token>"),                          # Google access token
    (re.compile(r"GOCSPX-[\w-]+"), "<token>"),                           # OAuth client secret
    (re.compile(r"(?<![\w/])1//[\w.-]+"), "<token>"),                    # Google refresh token
    (re.compile(r"(?i)\bBearer\s+\S+"), "Bearer <token>"),
    (re.compile(r"\S*\.config/gws-[^\s'\",;)]*"), "<gws-config>"),       # credentials and token cache paths
)
MAX_ERROR_CHARS = 200


_PATH_TAIL = r"[^\s'\",;)]*"
_ABS_PATHS = re.compile(r"(?<![\w.])(?:/Users|/private|/tmp|/home|/var)(?:/" + _PATH_TAIL + ")?")


def scrub_error(text: str, *config_dirs: Path) -> str:
    """Make gws failure text safe to print: no tokens, config or home paths, emails; capped.

    The configured config dir (SIB_CALENDAR_GWS_CONFIG or the default, its realpath, and any `config_dirs`
    given) is replaced wherever it lives, not only under ~/.config.
    """
    text = str(text)[:4096]
    for rx, rep in _SECRET_PATTERNS:
        text = rx.sub(rep, text)
    known = {str(d) for d in (config_dir(), *config_dirs)}
    known |= {os.path.realpath(k) for k in known}
    for path in sorted(known - {"", "/"}, key=len, reverse=True):
        text = re.sub(re.escape(path) + _PATH_TAIL, "<gws-config>", text)
    for home in {os.environ.get("HOME", ""), str(Path.home())} - {"", "/"}:
        text = re.sub(re.escape(home) + _PATH_TAIL, "<path>", text)
    text = _ABS_PATHS.sub("<path>", text)
    text = _EMAIL.sub("[link]", text)
    return " ".join(redact(text).split())[:MAX_ERROR_CHARS]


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
            raise CalendarLookupError(f"gws calendar events list failed: {scrub_error((proc.stderr or proc.stdout).strip(), cfg)}")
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


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SCRUB = (
    (re.compile(r"(?i)\b(?:https?://|www\.|tel:|mailto:)\S+"), "[link]"),
    (_EMAIL, "[link]"),
    # any host-looking token (label.label, with or without a path or query): meet.google.com/x, zoom.us/j/1?pwd=2
    (re.compile(r"(?<![\w@])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}(?:[/:?#]\S*)?"), "[link]"),
    (re.compile(r"(?<!\d)(?!\d{4}-\d{2}-\d{2}\b)\+?\d[\d\s().-]{6,}\d"), "[number]"),  # phones, meeting ids
    (re.compile(r"\b\d{6,}\b"), "[number]"),                                                # PINs
)


def _scrub(text: str) -> str:
    for rx, rep in _SCRUB:
        text = rx.sub(rep, text)
    return " ".join(text.split())[:120]


def _start(event: dict[str, Any]) -> Optional[tuple[date, str, str]]:
    """(New York date, display start, raw start) or None. The display start is the date for an all-day event,
    else the New York local time to the minute; the raw timestamp is only used to tell events apart."""
    raw = event.get("start")
    if not isinstance(raw, dict):
        return None
    if isinstance(raw.get("date"), str):  # all-day: the date is already local
        try:
            return date.fromisoformat(raw["date"]), raw["date"], raw["date"]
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
    local = dt.astimezone(TZ)
    return local.date(), local.strftime("%Y-%m-%dT%H:%M"), text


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
    reasons: list[str] = []
    guest = False
    for term in guest_terms:
        if _word(term).search(title):
            reasons.append(f"'{term}' is in the title")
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
    key = (parsed[2], title)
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
            failures.append(f"{label}: {scrub_error(e)}")
            continue
        except Exception as e:  # a runner bug must degrade to "ask the owner", not abort intake
            failures.append(f"{label}: {type(e).__name__}: {scrub_error(e)}")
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
                 else f"calendar lookup partly failed ({shown})")[:MAX_ERROR_CHARS]
    return LookupResult(candidates, error, (lo, hi))
