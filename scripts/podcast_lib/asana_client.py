"""Asana REST client for the SIB tracking tool (asana_tracking.py).

Reads (GET) retry on HTTP 429 (Retry-After) and on 5xx / transport errors. Writes
(POST, PUT) are never retried: a 429 means nothing was created and is surfaced; a
timeout, dropped connection or 5xx means the outcome is unknown and is raised as
OutcomeUnknown. The caller must re-list (the marker lookup in asana_tracking) before
creating anything again.

Writes are refused unless the client was built with writes_enabled=True. Every write
attempt and its result is appended to a 0600 JSONL log under ~/.config/sib-asana/
with the method, path (gids only), marker key, field NAMES and HTTP status. Bodies,
notes text and the token are never logged.

The PAT is read in-process from ASANA_PAT (environment, then scripts/podcast_lib/.env).
It is sent only in the Authorization header and is scrubbed from every error message.
"""
from __future__ import annotations

import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from scripts.podcast_lib.secrets_env import read_env_file
from scripts.podcast_lib.release.private import open_private, private_dir
from scripts.podcast_lib.release.redact import redact

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_PATH = REPO_ROOT / "scripts" / "podcast_lib" / ".env"
TOKEN_KEY = "ASANA_PAT"  # secret-guard: allow (env var NAME, not a secret value)
API_BASE = "https://app.asana.com/api/1.0"
LOG_DIR = Path("~/.config/sib-asana").expanduser()
LOG_PATH = LOG_DIR / "writes.jsonl"

READ_METHODS = frozenset({"GET"})
WRITE_METHODS = frozenset({"POST", "PUT"})
MAX_ATTEMPTS = 3          # reads only
MAX_WAIT_S = 120          # a Retry-After longer than this is surfaced, not slept on
MAX_PAGES = 500
PAGE_LIMIT = 100
SNIP_CHARS = 200


class AsanaError(RuntimeError):
    """Any Asana failure. The message is scrubbed of the token."""


class WritesDisabled(AsanaError):
    """A write was attempted on a client built for reads only. Nothing was sent."""


class AsanaRateLimited(AsanaError):
    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AsanaRefused(AsanaError):
    """A write got an HTTP 4xx. Asana refused it; nothing was created or changed."""


class OutcomeUnknown(AsanaError):
    """A write timed out, dropped, or returned 5xx: it may or may not have been applied."""


def load_token(env_path: Optional[Path] = None, environ: Optional[dict[str, str]] = None) -> str:
    """ASANA_PAT from the environment, else from the .env file. Never printed.

    The path is resolved at call time, so a patched ENV_PATH (tests, conftest) is the one read.
    """
    path = ENV_PATH if env_path is None else env_path
    env = os.environ if environ is None else environ
    value = (env.get(TOKEN_KEY) or "").strip()
    if not value:
        try:
            value = (read_env_file(path).get(TOKEN_KEY) or "").strip()
        except OSError as e:  # not 0600, a symlink, or another owner: refuse, do not read it
            raise AsanaError(f"{path.name} is unsafe to read: {e}") from None
    if not value:
        raise AsanaError(f"{TOKEN_KEY} is not set in scripts/podcast_lib/.env")
    return value


def _retry_after(resp: httpx.Response) -> int:
    try:
        return max(0, int(resp.headers.get("retry-after") or 0))
    except ValueError:
        return 0


class AsanaClient:
    def __init__(self, token: str, *, writes_enabled: bool = False,
                 transport: Optional[httpx.BaseTransport] = None, base_url: str = API_BASE,
                 log_path: Optional[Path] = None, sleep: Callable[[float], None] = time.sleep,
                 timeout: float = 30.0) -> None:
        if not token:
            raise AsanaError(f"{TOKEN_KEY} is empty")
        self._token = token
        self._writes = writes_enabled
        self._log_path = LOG_PATH if log_path is None else log_path  # resolved at call time
        self._base = base_url.rstrip("/")
        self._sleep = sleep
        self._http = httpx.Client(transport=transport, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "AsanaClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def writes_enabled(self) -> bool:
        return self._writes

    # ---- helpers ------------------------------------------------------------
    def _scrub(self, text: str) -> str:
        return redact(text.replace(self._token, "<redacted>"))

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    def _log(self, record: dict[str, Any]) -> None:
        private_dir(self._log_path.parent)
        fd = open_private(self._log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        try:
            os.write(fd, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ---- transport ----------------------------------------------------------
    def _request(self, method: str, path: str, *, params: Optional[dict[str, Any]] = None,
                 body: Optional[dict[str, Any]] = None, op: str = "read",
                 key: Optional[str] = None) -> dict[str, Any]:
        if method not in READ_METHODS | WRITE_METHODS:
            raise AsanaError(f"method {method!r} is not allowed")
        if not path.startswith("/"):
            raise AsanaError("path must start with /")
        write = method in WRITE_METHODS
        if write and not self._writes:
            raise WritesDisabled(f"{op}: this run is read-only; nothing was sent")
        data_fields = sorted((body or {}).get("data", {}).keys()) if body else []
        if write:
            self._log({"at": self._now(), "phase": "attempt", "op": op, "method": method,
                       "path": path, "key": key, "fields": data_fields})
        attempts = 1 if write else MAX_ATTEMPTS
        url = f"{self._base}{path}"
        resp: Optional[httpx.Response] = None
        for attempt in range(1, attempts + 1):
            try:
                resp = self._http.request(method, url, params=params, json=body, headers=self._headers())
            except httpx.HTTPError as e:
                name = type(e).__name__
                if write:
                    self._log({"at": self._now(), "phase": "result", "op": op, "method": method,
                               "path": path, "key": key, "status": f"transport:{name}"})
                    raise OutcomeUnknown(f"{op}: no reply ({name}); the change may or may not have been "
                                         "applied. Nothing was retried. Run plan (reads only) before apply again.")
                if attempt == attempts:
                    raise AsanaError(f"GET {path} failed after {attempts} attempts: {name}")
                self._sleep(min(2 ** attempt, 10))
                continue
            status = resp.status_code
            if status == 429:
                wait = _retry_after(resp) or 5 * attempt
                if write:
                    self._log({"at": self._now(), "phase": "result", "op": op, "method": method,
                               "path": path, "key": key, "status": status})
                    raise AsanaRateLimited(f"{op} was rate limited (Retry-After {wait}s); nothing was "
                                           "created. Not retried.", wait)
                if attempt == attempts or wait > MAX_WAIT_S:
                    raise AsanaRateLimited(f"GET {path} rate limited; retry in {wait}s", wait)
                self._sleep(wait + random.uniform(0, 1))
                continue
            if status >= 500 and not write and attempt < attempts:
                self._sleep(min(2 ** attempt, 10))
                continue
            break
        assert resp is not None
        status = resp.status_code
        if write:
            self._log({"at": self._now(), "phase": "result", "op": op, "method": method,
                       "path": path, "key": key, "status": status})
        if status >= 400:
            snippet = self._scrub(resp.text or "")[:SNIP_CHARS]
            if write and status >= 500:
                raise OutcomeUnknown(f"{op}: HTTP {status}; the change may or may not have been applied. "
                                     f"Nothing was retried. {snippet}")
            if write:
                raise AsanaRefused(f"{op}: HTTP {status}, refused. {snippet}")
            raise AsanaError(f"GET {path} failed: HTTP {status}. {snippet}")
        unreadable = "the change may or may not have been applied; nothing was retried. Re-plan (reads only) before applying again."
        try:
            payload = resp.json()
        except ValueError as e:
            if write:
                raise OutcomeUnknown(f"{op}: HTTP {status} but the reply could not be parsed; {unreadable}") from e
            raise AsanaError(f"GET {path} returned non-JSON") from e
        if not isinstance(payload, dict):
            if write:
                raise OutcomeUnknown(f"{op}: HTTP {status} with an unexpected reply shape; {unreadable}")
            raise AsanaError(f"GET {path} returned an unexpected shape")
        return payload

    # ---- public methods -----------------------------------------------------
    def get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        return self._request("GET", path, params=params)["data"]

    def get_all(self, path: str, params: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        """Every page of a list endpoint, following next_page.offset."""
        items: list[dict[str, Any]] = []
        offset: Optional[str] = None
        for _ in range(MAX_PAGES):
            page_params = {**(params or {}), "limit": PAGE_LIMIT}
            if offset:
                page_params["offset"] = offset
            payload = self._request("GET", path, params=page_params)
            items.extend(payload.get("data") or [])
            nxt = payload.get("next_page") or {}
            offset = nxt.get("offset") if isinstance(nxt, dict) else None
            if not offset:
                return items
        raise AsanaError(f"GET {path}: more than {MAX_PAGES} pages; refusing to continue")

    def post(self, path: str, data: dict[str, Any], *, op: str, key: Optional[str] = None) -> Any:
        return self._request("POST", path, body={"data": data}, op=op, key=key)["data"]

    def put(self, path: str, data: dict[str, Any], *, op: str, key: Optional[str] = None) -> Any:
        return self._request("PUT", path, body={"data": data}, op=op, key=key)["data"]
