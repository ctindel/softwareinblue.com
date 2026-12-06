"""Clip definitions from the per-episode Google Sheet (`Episode_NN_clips`).

Sheet layout (Sheet1):
  A = clip number, B = start timestamp in the main video (HH:MM:SS),
  C = '"start quote" up through <end timestamp> "end quote"',
  D = description (may be blank), E = text overlay.
Rows are ragged (trailing empties are dropped by the API). A row whose B-E cells
are all empty is a placeholder past the last real clip and is skipped; a row
with any of B-E filled must be a complete clip or it fails loud.

Only the pure parsing is unit-tested offline; `fetch_clips_sheet` shells out
to the `gws` CLI with the Gmail/OAuth config dir.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from scripts.podcast_lib.secrets_env import subprocess_env

SIB_DRIVE_ROOT_ID = "1-sRbmHH6_S_fGJnATlMspUPs2OX9RaJR"
GWS_CONFIG_DIR = Path("~/.config/gws-gmail-ctindel").expanduser()
SHEET_RANGE = "A1:Z50"
SHEET_MAX_ROWS = 50  # SHEET_RANGE holds at most this many rows
GWS_ERROR_CHARS = 300


class ClipSheetError(Exception):
    """Raised when the clip sheet is missing, unreadable, or malformed."""


@dataclass(frozen=True)
class ClipDef:
    number: int
    start_s: float
    end_s: float
    start_quote: str
    end_quote: str
    description: str
    overlay: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_TS_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_INT_RE = re.compile(r"[0-9]+")

# '"start" [.,;] up through 00:06:36 "end"'  — quotes are optional on the end.
_BOUNDS_RE = re.compile(
    r'^\s*["“]?(?P<start>.+?)["”]?\s*[.,;]?\s*'
    r'\b(?:up\s+through|through|until|to)\b\s*'
    r'(?P<end_ts>\d{1,2}:\d{2}(?::\d{2})?)\s*'
    r'["“]?(?P<end>.*?)["”]?\s*$',
    re.IGNORECASE,
)
# Preferred form: when the start quote itself contains "through", only the
# real connective directly before the end timestamp can be "up through".
_UP_THROUGH_RE = re.compile(
    r'^\s*["“]?(?P<start>.+?)["”]?\s*[.,;]?\s*'
    r'\bup\s+through\b\s*'
    r'(?P<end_ts>\d{1,2}:\d{2}(?::\d{2})?)\s*'
    r'["“]?(?P<end>.*?)["”]?\s*$',
    re.IGNORECASE,
)
_START_JUNK_RE = re.compile(r"[.,;…\s]*$")


def format_hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def parse_timestamp(raw: str) -> float:
    """'HH:MM:SS' or 'MM:SS' → seconds. The sheet uses MM:SS for end times
    like '17:10' (17 min 10 s)."""
    s = (raw or "").strip()
    if not _TS_RE.match(s):
        raise ClipSheetError(f"bad timestamp {raw!r}: expected HH:MM:SS or MM:SS")
    parts = [int(p) for p in s.split(":")]
    if len(parts) == 3:
        h, m, sec = parts
        if m >= 60 or sec >= 60:
            raise ClipSheetError(f"bad timestamp {raw!r}: minutes/seconds must be < 60")
        return float(h * 3600 + m * 60 + sec)
    m, sec = parts
    if sec >= 60:
        raise ClipSheetError(f"bad timestamp {raw!r}: seconds must be < 60")
    return float(m * 60 + sec)


def parse_bounds(raw: str) -> tuple[str, str, str]:
    """Split a 'Starting / ending with' cell into (start_quote, end_ts, end_quote)."""
    m = _UP_THROUGH_RE.match(raw or "") or _BOUNDS_RE.match(raw or "")
    if not m:
        raise ClipSheetError(
            f"cannot parse 'Starting / ending with' cell {raw!r}: "
            'expected \'"start" up through HH:MM:SS "end"\''
        )
    start = _START_JUNK_RE.sub("", m.group("start").strip()).strip()
    return start, m.group("end_ts"), m.group("end").strip()


def _cell(row: list[str], idx: int) -> str:
    return (row[idx] if idx < len(row) else "").strip()


def _is_timestamp(raw: str) -> bool:
    try:
        parse_timestamp(raw)
    except ClipSheetError:
        return False
    return True


def parse_clips_sheet(values: list[list[str]]) -> list[ClipDef]:
    clips: list[ClipDef] = []
    seen: set[int] = set()
    for i, row in enumerate(values):
        num_raw = _cell(row, 0)
        ts_raw, bounds_raw = _cell(row, 1), _cell(row, 2)
        # Row 1 is a header only when column A is not a clip number (a number in A
        # is data, so a bad timestamp in B must fail rather than vanish).
        if i == 0 and not _INT_RE.fullmatch(num_raw) and not _is_timestamp(ts_raw):
            continue
        if not any(_cell(row, k) for k in range(1, 5)):
            continue  # placeholder row: only the clip number (or nothing) in A
        if not _INT_RE.fullmatch(num_raw):
            raise ClipSheetError(f"row {i + 1}: clip number {num_raw!r} is not an integer")
        number = int(num_raw)
        if number in seen:
            raise ClipSheetError(f"row {i + 1}: duplicate clip number {number}")
        seen.add(number)
        try:
            start_s = parse_timestamp(ts_raw)
            start_q, end_ts, end_q = parse_bounds(bounds_raw)
            end_s = parse_timestamp(end_ts)
        except ClipSheetError as e:
            raise ClipSheetError(f"clip {number} (row {i + 1}): {e}") from e
        if end_s <= start_s:
            raise ClipSheetError(
                f"clip {number}: end {end_ts} is not after start {ts_raw}"
            )
        clips.append(ClipDef(
            number=number, start_s=start_s, end_s=end_s,
            start_quote=start_q, end_quote=end_q,
            description=_cell(row, 3), overlay=_cell(row, 4),
        ))
    return clips


# ---- gws plumbing ---------------------------------------------------------

def _snip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= GWS_ERROR_CHARS else text[:GWS_ERROR_CHARS] + "…"


GWS_TIMEOUT_S = 120


def _gws_json(args: list[str]) -> Any:
    """Run `gws <args>` against the Gmail OAuth config and parse its JSON.
    The CLI may print banners or log lines first, so each line that begins with
    a brace or bracket is tried in turn as the start of the payload."""
    env = subprocess_env({"GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(GWS_CONFIG_DIR)})  # no credentials in the child (SEC-L1)
    try:
        # stdin closed so a login prompt cannot wait on us; a timeout so a hung CLI cannot.
        proc = subprocess.run(["gws", *args], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=GWS_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        raise ClipSheetError(f"gws {' '.join(args[:3])} timed out after {GWS_TIMEOUT_S}s") from e
    except OSError as e:
        raise ClipSheetError(f"cannot run gws: {e}") from e
    if proc.returncode != 0:
        raise ClipSheetError(f"gws {' '.join(args[:3])} failed: {_snip(proc.stderr)}")
    lines = proc.stdout.splitlines()
    candidates = [i for i, line in enumerate(lines) if line.startswith(("{", "["))]
    if not candidates:
        raise ClipSheetError(f"gws returned no JSON: {_snip(proc.stdout)!r}")
    decoder = json.JSONDecoder()
    for i in candidates:
        try:
            payload, _end = decoder.raw_decode("\n".join(lines[i:]))
            return payload
        except json.JSONDecodeError:
            continue
    raise ClipSheetError("gws returned malformed JSON")


SPREADSHEET_MIME = "application/vnd.google-apps.spreadsheet"


def _list_children(parent_id: str, mime_type: Optional[str] = None) -> list[dict[str, Any]]:
    """Every child of a folder, following nextPageToken, so counts are exact."""
    query = f"'{parent_id}' in parents and trashed = false"
    if mime_type:
        query += f" and mimeType = '{mime_type}'"
    files: list[dict[str, Any]] = []
    token: Optional[str] = None
    while True:
        params: dict[str, Any] = {"q": query, "pageSize": 1000,
                                  "fields": "nextPageToken,files(id,name,mimeType)"}
        if token:
            params["pageToken"] = token
        data = _gws_json(["drive", "files", "list", "--params", json.dumps(params)])
        files.extend(data.get("files", []))
        token = data.get("nextPageToken")
        if not token:
            return files


def find_clips_sheet_id(episode_num: int) -> str:
    """Locate Episode_NN/Episode_NN_clips under the SIB Drive root."""
    folder_re = re.compile(rf"^Episode_0*{episode_num}$")
    folders = [f for f in _list_children(SIB_DRIVE_ROOT_ID) if folder_re.match(f["name"])]
    if not folders:
        raise ClipSheetError(f"no Episode_{episode_num} folder under the SIB Drive root")
    sheet_re = re.compile(rf"^Episode_0*{episode_num}_clips$")
    matches = [child["id"] for folder in folders
               for child in _list_children(folder["id"], mime_type=SPREADSHEET_MIME)
               if sheet_re.match(child["name"]) and child.get("mimeType") == SPREADSHEET_MIME]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ClipSheetError(f"no Episode_{episode_num}_clips sheet inside Episode_{episode_num} folder")
    raise ClipSheetError(f"found {len(matches)} spreadsheets named Episode_{episode_num}_clips; expected exactly one")


def fetch_clips_values(sheet_id: str) -> list[list[str]]:
    data = _gws_json(["sheets", "spreadsheets", "values", "get", "--params", json.dumps({
        "spreadsheetId": sheet_id, "range": SHEET_RANGE,
    })])
    values = data.get("values", [])
    # Truncation only matters when the last row of the range is still in use:
    # a pre-numbered template of blank rows is fine at any length.
    last = values[SHEET_MAX_ROWS - 1] if len(values) >= SHEET_MAX_ROWS else []
    if any(_cell(last, k) for k in range(1, 5)):
        raise ClipSheetError(
            f"row {SHEET_MAX_ROWS} of the sheet is in use, so the range {SHEET_RANGE} may be "
            "truncated and later clips could be missing; widen SHEET_RANGE in clips_sheet.py")
    return values


def fetch_clips_sheet(episode_num: int) -> list[ClipDef]:
    return parse_clips_sheet(fetch_clips_values(find_clips_sheet_id(episode_num)))
