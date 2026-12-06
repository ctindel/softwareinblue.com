"""Append-only per-episode event log (JSONL), the raw material for retrospectives.

One line per event; lines are never rewritten. Values typed by the user are
never logged, only the key and whether a default was changed.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .private import open_private
from .redact import redact

# type -> required fields (besides `at`, `episode`, `type`)
SCHEMA: dict[str, tuple[str, ...]] = {
    "tick": ("exit_code", "only"),
    "transition": ("step", "from", "to", "message", "link"),
    "answer": ("key", "had_default", "changed_default"),
    "override": ("action", "step", "note"),
    "retro": ("edits", "summary"),
    "retro_snapshot": ("head", "count", "digest"),
}


class EventError(Exception):
    pass


def events_path(state_path: Path) -> Path:
    return Path(state_path).with_suffix(".events.jsonl")


def append(path: Path, episode: int, now: datetime, type: str, **fields: Any) -> dict[str, Any]:
    if type not in SCHEMA:
        raise EventError(f"Unknown event type: {type}")
    if set(fields) != set(SCHEMA[type]):
        raise EventError(f"Event {type} needs exactly {sorted(SCHEMA[type])}, got {sorted(fields)}")
    fields = {k: redact(v) if isinstance(v, str) else v for k, v in fields.items()}
    event = {"at": now.isoformat(), "episode": episode, "type": type, **fields}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = open_private(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)  # no symlink following, 0600, owner checked
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(event) + "\n")
    return event


def read(path: Path) -> list[dict[str, Any]]:
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
