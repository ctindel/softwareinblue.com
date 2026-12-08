"""One place that turns a stored time value into an aware datetime."""
from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Optional
from zoneinfo import ZoneInfo

# The show publishes on US Eastern time. A publish time typed without an offset means this zone,
# never the machine's local zone (which only happens to be Eastern on the production Mac).
SHOW_ZONE = ZoneInfo("America/New_York")


def parse_when(value: Any, *, naive: Optional[tzinfo] = timezone.utc) -> datetime:
    """ISO-8601 string (with or without `Z`/offset), or epoch seconds/millis, as an aware datetime.

    A string without an offset is read in `naive` (UTC by default; pass None for the
    machine's local zone, which is how a typed publish time is meant).
    """
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().replace(".", "", 1).isdigit()):
        n = float(value)
        return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
    s = str(value).strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=naive) if naive is not None else dt.astimezone()
    return dt


def parse_publish_time(value: Any) -> datetime:
    """A publish time the user typed or stored: naive means America/New_York, and the result is aware."""
    return parse_when(value, naive=SHOW_ZONE)
