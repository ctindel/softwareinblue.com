"""Buffer MCP client for the SIB publishing pipeline.

Talks to Buffer's MCP server (Streamable HTTP, JSON-RPC 2.0 over httpx). Only the tools in READ_TOOLS are sent
as reads; `create_post` is the one write. Reads back off on HTTP 429 (Retry-After, seconds or an HTTP date).
A write is never retried. A timeout, a dropped connection, a 5xx or an unparseable answer on a write is
OutcomeUnknown: the post may exist, and the caller must look (list_posts) before doing anything else.

The API key is read from scripts/podcast_lib/.env through secrets_env.read_env_file (0600, no symlink) and
is never printed, put in argv or a child environment, or left in an exception message (see _scrub).

UNVERIFIED against the live server: the exact create_post response shape (see post_id_of), and the 429 timing.
The read-only smoke script is the only live call made so far.
"""
from __future__ import annotations

import email.utils
import json
import math
import re
import os
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import httpx

from scripts.podcast_lib import clip_llm, platform_limits
from scripts.podcast_lib.release.redact import redact
from scripts.podcast_lib.release.timeutil import SHOW_ZONE, parse_publish_time
from scripts.podcast_lib.secrets_env import read_env_file

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_PATH = REPO_ROOT / "scripts" / "podcast_lib" / ".env"
# Two Buffer accounts. Each account's key names, in the order they are read. Account a's legacy name is a fallback
# only (kept for whatever still reads BUFFER_API_KEY, e.g. the Hermes deployment's own .env); new setups use the
# first name. Account b is the softwareinblue.com login (X and Instagram).
LEGACY_KEY_NAME = "BUFFER_API_KEY"
ACCOUNT_KEYS: dict[str, tuple[str, ...]] = {
    "a": ("CHAD_TINDEL_NET_BUFFER_API_KEY", LEGACY_KEY_NAME),
    "b": ("CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY",),
}
ACCOUNTS = tuple(ACCOUNT_KEYS)
KEY_NAMES = frozenset(name for names in ACCOUNT_KEYS.values() for name in names)
PROFILE_ENV = "SIB_BUFFER_LINKEDIN_PROFILE"
DEFAULT_PROFILE_NAME = "ctindel"  # the personal LinkedIn profile's name in Buffer (exact match)
MCP_URL = "https://mcp.buffer.com/mcp"
PROTOCOL_VERSION = "2025-06-18"

READ_TOOLS = frozenset({"get_account", "list_channels", "get_channel", "list_posts", "get_post"})
WRITE_TOOLS = frozenset({"create_post"})

MAX_ATTEMPTS = 3          # reads only
MAX_WAIT_S = 900          # a Retry-After longer than this is surfaced, not slept on
READ_TIMEOUT_S = 60.0
WRITE_TIMEOUT_S = 120.0   # create_post can be slow to answer; a timeout here is OutcomeUnknown, not a retry
DEFAULT_CATEGORY_ID = "22"  # YouTube "People & Blogs"
YOUTUBE_TITLE_MAX = 100     # UTF-16 units
YOUTUBE_DESCRIPTION_MAX = 5000
LINKEDIN_TEXT_MAX = platform_limits.LINKEDIN_TEXT_MAX  # one number for the skip and the backstop
DEDUP_WINDOW = timedelta(minutes=2)
MAX_PAGES = 10


class BufferError(RuntimeError):
    """Anything Buffer-related that failed. The message is already scrubbed of the key."""


class BufferRateLimited(BufferError):
    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BufferRefused(BufferError):
    """Refused before a write happened (validation, dedup, cap, missing channel). Nothing was created."""


class DuplicatePost(BufferRefused):
    pass


class CapReached(BufferRefused):
    pass


class ChannelError(BufferError):
    """A channel is missing, disconnected or ambiguous. The message names which one."""


class OutcomeUnknown(BufferError):
    """A write timed out, dropped, or answered something unreadable: it may or may not have been created.
    Look with list_posts before trying again."""


def _is_rate_wrapped(p: Any) -> bool:
    return (isinstance(p, list) and len(p) == 2 and isinstance(p[1], dict) and set(p[1]) == {"rateLimit"})


def key_names(account: str) -> tuple[str, ...]:
    if account not in ACCOUNT_KEYS:
        raise BufferError(f"unknown Buffer account {account!r}; use one of {', '.join(ACCOUNTS)}")
    return ACCOUNT_KEYS[account]


def load_key(env_path: Optional[Path] = None, account: str = "a") -> str:
    """The account's key: for each of the account's names in order, the process environment (an explicit export), then
    the .env file. Never printed. The first name that has a value wins, wherever it is set. The path is read at call time, so a test that patches
    ENV_PATH is honoured."""
    names = key_names(account)
    env_path = ENV_PATH if env_path is None else env_path
    unsafe: Optional[OSError] = None
    try:
        from_file = read_env_file(env_path)
    except OSError as e:
        from_file, unsafe = {}, e
    for name in names:  # test_buffer_accounts.py and test_review_round_p44.py::test_c5_*: name order, then place
        value = os.environ.get(name, "").strip() or (from_file.get(name) or "").strip()
        if value:
            return value
    if unsafe is not None:
        raise BufferError(f"{env_path.name} is unsafe to read ({unsafe}); it must be a 0600 file you own") from None
    raise BufferError(f"{' or '.join(names)} is not set in scripts/podcast_lib/.env (Buffer account {account})")


def _scrub(text: str, key: Optional[str]) -> str:
    if key:
        text = text.replace(key, "<redacted>")
    return redact(text)


def utf16_len(text: str) -> int:
    """Length in UTF-16 code units: what Buffer and YouTube count, and where emoji count as two."""
    return len(text.encode("utf-16-le")) // 2


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    display_name: str
    service: str
    type: str
    is_disconnected: bool
    is_locked: bool

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "Channel":
        return cls(id=d["id"], name=d.get("name") or "", display_name=d.get("displayName") or "",
                   service=d.get("service") or "", type=d.get("type") or "",
                   is_disconnected=bool(d.get("isDisconnected")), is_locked=bool(d.get("isLocked")))


def retry_after_seconds(value: Optional[str], now: Optional[datetime] = None) -> int:
    """Retry-After as seconds ("120") or as an HTTP date. Unknown or past values are 0."""
    if not value:
        return 0
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return max(0, int(seconds)) if math.isfinite(seconds) else 0  # "inf" and "nan" are unknown, not a crash
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, int((when - (now or datetime.now(timezone.utc))).total_seconds()))


class BufferClient:
    """One MCP session. `transport` is injected by tests; None means the real network."""

    def __init__(self, key: str, *, transport: Optional[httpx.BaseTransport] = None,
                 url: str = MCP_URL, sleep: Callable[[float], None] = time.sleep,
                 timeout: float = READ_TIMEOUT_S) -> None:
        self._key = key
        self._url = url
        self._sleep = sleep
        self._timeout = timeout
        self._http = httpx.Client(transport=transport, timeout=timeout)
        self._initialized = False
        self._session: Optional[str] = None  # None when the server sent no session id: then none is sent
        self.last_rate_limit: Any = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "BufferClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- transport -----------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self._key}", "Accept": "application/json, text/event-stream",
             "Content-Type": "application/json"}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    def _send(self, payload: dict[str, Any], *, timeout: Optional[float] = None) -> httpx.Response:
        try:
            return self._http.post(self._url, headers=self._headers(), json=payload,
                                   timeout=timeout or self._timeout)
        except httpx.HTTPError as e:
            raise BufferError(_scrub(f"Buffer request failed: {type(e).__name__}", self._key)) from e

    @staticmethod
    def _parse(resp: httpx.Response) -> Any:
        ctype = resp.headers.get("content-type", "")
        body = resp.text
        if "text/event-stream" in ctype:
            msgs = [json.loads(ln[5:].strip()) for ln in body.splitlines() if ln.startswith("data:")]
            return msgs[-1] if msgs else None
        return json.loads(body) if body.strip() else None

    def _ensure_session(self) -> None:
        if self._initialized:
            return
        resp = self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "sib-podcast", "version": "1"}}})
        if resp.status_code in (401, 403):
            raise BufferError(f"Buffer refused the key (HTTP {resp.status_code})")
        if resp.status_code != 200:
            raise BufferError(_scrub(f"Buffer initialize failed with HTTP {resp.status_code}", self._key))
        self._session = resp.headers.get("mcp-session-id") or None
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    # ---- tool calls ----------------------------------------------------------------
    def call(self, tool: str, args: dict[str, Any]) -> Any:
        """Call one tool. Reads retry on 429; writes never do. Returns the first JSON content item."""
        if tool not in READ_TOOLS | WRITE_TOOLS:
            raise BufferError(f"tool {tool!r} is not on the allowlist")
        write = tool in WRITE_TOOLS
        self._ensure_session()
        payload = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                resp = self._send(payload, timeout=WRITE_TIMEOUT_S if write else None)
            except BufferError:
                if write:
                    raise OutcomeUnknown(f"{tool}: no answer from Buffer; the post may or may not exist. "
                                         "Check list_posts before trying again") from None
                raise
            if resp.status_code == 429:
                retry_after = retry_after_seconds(resp.headers.get("retry-after"))
                if write:
                    raise BufferRateLimited(f"{tool} was rate limited (Retry-After {retry_after}s); "
                                            "nothing was created. Not retried.", retry_after)
                if attempt == MAX_ATTEMPTS or not 0 < retry_after <= MAX_WAIT_S:
                    raise BufferRateLimited(f"{tool} rate limited; retry in {retry_after}s", retry_after)
                self._sleep(retry_after + random.uniform(0, 5))
                continue
            if resp.status_code in (401, 403):
                raise BufferError(f"Buffer refused the key (HTTP {resp.status_code})")
            if write and resp.status_code >= 500:
                raise OutcomeUnknown(f"{tool}: Buffer answered HTTP {resp.status_code}; the post may or may not "
                                     "exist. Check list_posts before trying again")
            if resp.status_code != 200:
                raise BufferError(_scrub(f"{tool}: HTTP {resp.status_code}", self._key))
            try:
                parsed = self._parse(resp)
            except ValueError as e:
                if write:
                    raise OutcomeUnknown(f"{tool}: Buffer's answer could not be read; the post may or may not "
                                         "exist. Check list_posts before trying again") from e
                raise BufferError(f"{tool}: unreadable answer from Buffer") from e
            return self._unwrap(tool, parsed, write=write)
        raise AssertionError("unreachable")  # pragma: no cover

    def _unwrap(self, tool: str, msg: Any, *, write: bool = False) -> Any:
        """The tool's payload. A shape we do not read is an OutcomeUnknown on a write (it may have been created) and a
        BufferError on a read; never a bare AttributeError or TypeError."""
        try:
            return self._unwrap_answer(tool, msg, write=write)
        except (AttributeError, TypeError, KeyError, IndexError) as e:
            if write:
                raise OutcomeUnknown(f"{tool}: Buffer's answer has a shape this client does not read; the post may or "
                                     "may not exist. Check list_posts before trying again") from e
            raise BufferError(f"{tool}: Buffer's answer has a shape this client does not read") from e

    def _unwrap_answer(self, tool: str, msg: Any, *, write: bool = False) -> Any:
        result = (msg or {}).get("result") if isinstance(msg, dict) else None
        if result is None:
            if write:
                raise OutcomeUnknown(f"{tool}: Buffer's answer had no result; the post may or may not exist. "
                                     "Check list_posts before trying again")
            err = (msg or {}).get("error", {}) if isinstance(msg, dict) else {}
            raise BufferError(_scrub(f"{tool}: JSON-RPC error {err.get('code')}: {err.get('message')}", self._key))
        items = result.get("content") or []
        texts = [i.get("text", "") for i in items if i.get("type") == "text"]
        payloads_raw = []
        for t in texts:
            try:
                payloads_raw.append(json.loads(t))
            except ValueError:
                payloads_raw.append(t)
        # The live server may send one item holding [payload, {"rateLimit": ...}]: keep the payload, drop the wrapper.
        payloads = [p[0] if _is_rate_wrapped(p) else p for p in payloads_raw]
        for p in payloads_raw:
            if _is_rate_wrapped(p):
                self.last_rate_limit = p[1]["rateLimit"]
        for p in payloads:
            if isinstance(p, dict) and "rateLimit" in p:
                self.last_rate_limit = p["rateLimit"]
        if result.get("isError"):
            detail = _scrub(f"{tool} failed: {' '.join(str(p) for p in payloads)[:500]}", self._key)
            # On a write, Buffer answered with a refusal: nothing was created.
            raise (BufferRefused(detail) if write else BufferError(detail))
        data = [p for p in payloads if not (isinstance(p, dict) and set(p) == {"rateLimit"})]
        if not data:
            if write:
                raise OutcomeUnknown(f"{tool}: empty answer; the post may or may not exist. "
                                     "Check list_posts before trying again")
            raise BufferError(f"{tool}: empty response")
        return data[0] if len(data) == 1 else data

    # ---- typed reads ---------------------------------------------------------------
    def get_account(self) -> dict[str, Any]:
        return self.call("get_account", {})

    def list_channels(self, org_id: str) -> list[Channel]:
        data = self.call("list_channels", {"organizationId": org_id})
        return [Channel.from_json(d) for d in data]

    def get_channel(self, channel_id: str) -> dict[str, Any]:
        return self.call("get_channel", {"channelId": channel_id})

    def list_posts(self, org_id: str, *, channel_ids: Optional[list[str]] = None,
                   status: Optional[list[str]] = None,
                   due_at: Optional[tuple[datetime, datetime]] = None) -> list[dict[str, Any]]:
        """Every matching post, following cursors (at most MAX_PAGES pages of 100). No createdAt limit is set."""
        posts: list[dict[str, Any]] = []
        after: Optional[str] = None
        for _ in range(MAX_PAGES):
            args: dict[str, Any] = {"organizationId": org_id, "first": 100}
            if channel_ids:
                args["channelIds"] = channel_ids
            if status:
                args["status"] = status
            if due_at:
                args["dueAt"] = {"start": _iso_z(due_at[0]), "end": _iso_z(due_at[1])}
            if after:
                args["after"] = after
            page = self.call("list_posts", args)
            if not isinstance(page, dict) or not isinstance(page.get("edges", []), list):
                raise BufferError("list_posts: Buffer's answer has a shape this client does not read")
            try:
                posts.extend(e["node"] for e in page.get("edges", []))
            except (TypeError, KeyError) as e:
                raise BufferError("list_posts: Buffer's answer has a shape this client does not read") from e
            info = page.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                return posts
            after = info.get("endCursor")
            if not after:
                raise BufferError("list_posts said there is another page but gave no cursor")
        raise BufferError(f"list_posts returned more than {MAX_PAGES * 100} posts; narrow the filter")

    def get_post(self, post_id: str) -> dict[str, Any]:
        return self.call("get_post", {"postId": post_id})

    # ---- the one write ------------------------------------------------------------
    def create_post(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.call("create_post", args)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---- pure helpers (no network) --------------------------------------------------

def eastern_due_at(value: str, *, now: Optional[datetime] = None) -> str:
    """A publish time as ISO with the America/New_York offset. Naive input means Eastern.

    Refuses a time that is not in the future: Buffer would reject it, and a past time is a typo.
    """
    when = parse_publish_time(value).astimezone(SHOW_ZONE)
    current = now or datetime.now(timezone.utc)
    if when <= current:
        raise BufferRefused(f"publish time {value!r} is not in the future")
    return when.isoformat(timespec="seconds")


def post_id_of(payload: Any) -> str:
    """The id of a created post. UNVERIFIED shape: accepts {post:{id}} or {id}. A {message} is a refusal.
    Anything else means the post may exist without an id we can record: OutcomeUnknown."""
    if isinstance(payload, dict):
        if isinstance(payload.get("post"), dict) and payload["post"].get("id"):
            return str(payload["post"]["id"])
        if payload.get("id"):
            return str(payload["id"])
        if payload.get("message"):
            raise BufferRefused(f"Buffer did not create the post: {payload['message']}")
    raise OutcomeUnknown("create_post returned no post id; the post may exist. Check Buffer (list_posts) first")


def _as_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def media_marker(payload: dict[str, Any]) -> str:
    """The media a planned post carries (a video URL or a link attachment). Empty for text-only posts."""
    urls: list[str] = []
    for a in payload.get("assets") or []:
        video = a.get("video") if isinstance(a, dict) else None
        if isinstance(video, dict) and video.get("url"):
            urls.append(video["url"])
    link = ((payload.get("metadata") or {}).get("linkedin") or {}).get("linkAttachment") or {}
    if link.get("url"):
        urls.append(link["url"])
    return "|".join(sorted(urls))


def _same_text_and_time(node: dict[str, Any], *, channel_id: str, text: str, due_at: str) -> bool:
    if node.get("channelId") != channel_id or not node.get("dueAt"):
        return False
    if " ".join(str(node.get("text") or "").split()) != " ".join(text.split()):
        return False
    return abs(_as_utc(node["dueAt"]) - _as_utc(due_at)) <= DEDUP_WINDOW


def _video_urls(node: dict[str, Any]) -> set[str]:
    """Every https URL in the node's assets. Buffer may rewrite them, so they are only ever compared, never trusted."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str) and value.startswith("https://"):
            found.add(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
    walk(node.get("assets") or [])
    return found


def same_post(node: dict[str, Any], *, channel_id: str, text: str, due_at: str, media: str = "") -> bool:
    """Is this existing post the one we are about to create? Same channel, same text (whitespace-folded) and due
    within DEDUP_WINDOW identify it. Media is only a tiebreaker: when the node carries a video URL and it is not
    ours, the node is the sibling variant (V and H share text and time). Status is ignored."""
    if not _same_text_and_time(node, channel_id=channel_id, text=text, due_at=due_at):
        return False
    urls = _video_urls(node)
    return not (media and urls and media not in urls)


SHOW_DOMAIN = "softwareinblue.com"  # the footer's own domain: a link to the show is not a stray link


def validate_public_text(text: str, *, field: str, handles: Iterable[str] = (), limit: Optional[int] = None,
                         multiline: bool = True, allow_empty: bool = False,
                         allowed_links: Iterable[str] = ()) -> None:
    """The one text check before a publish: no control or bidi/zero-width characters, no empty field, a length in
    UTF-16 units, and the clip_llm rules for links and @mentions. A link is allowed only when it is one the
    metadata YAML supplies (`allowed_links`) or the show's own domain; any other dotted token is refused.
    Raises BufferRefused."""
    problems: list[str] = []
    if not text.strip():
        if not allow_empty:
            problems.append(f"{field} is empty")
    else:
        problems += clip_llm._format_errors(field, text, multiline=multiline)
        scan = text
        own = {SHOW_DOMAIN, f"https://{SHOW_DOMAIN}"}
        for link in sorted({a for a in allowed_links if a} | own, key=len, reverse=True):
            # Whole tokens only: "softwareinblue.com" inside "x.softwareinblue.com.evil.io" is not the show's link.
            scan = re.sub(rf"(?<![\w.-]){re.escape(link)}(?![\w.-])", " ", scan, flags=re.IGNORECASE)
        problems += clip_llm._url_errors(field, scan, handles)
        # Handles are checked outside the allowed links: a footer link such as tiktok.com/@softwareinblue is a link.
        problems += clip_llm._handle_errors(field, scan, handles)
        if limit is not None and utf16_len(text) > limit:
            problems.append(f"{field} is {utf16_len(text)} UTF-16 units; the limit is {limit}")
    if problems:
        raise BufferRefused("; ".join(problems))


def youtube_metadata(title: str, description: str, *, privacy: str = "public",
                     category_id: str = DEFAULT_CATEGORY_ID, short: bool = True) -> dict[str, Any]:
    """The YouTube block of create_post metadata. Length and bracket rules here; the full text check
    (buffer_publish.validate_payloads) runs in every command, dry run included."""
    if not title.strip():
        raise BufferRefused("YouTube title is empty")
    if utf16_len(title) > YOUTUBE_TITLE_MAX:
        raise BufferRefused(f"YouTube title is {utf16_len(title)} UTF-16 units; the limit is {YOUTUBE_TITLE_MAX}")
    if utf16_len(description) > YOUTUBE_DESCRIPTION_MAX:
        raise BufferRefused(f"YouTube description is {utf16_len(description)} UTF-16 units; "
                            f"the limit is {YOUTUBE_DESCRIPTION_MAX}")
    for label, value in (("title", title), ("description", description)):
        if "<" in value or ">" in value:
            raise BufferRefused(f"YouTube {label} contains '<' or '>', which is refused; remove it")
    if privacy not in ("public", "private", "unlisted"):
        raise BufferRefused(f"privacy must be public, private or unlisted, not {privacy!r}")
    return {"youtube": {"type": "short" if short else "regularVideo", "title": title,
                        "categoryId": str(category_id), "privacy": privacy, "madeForKids": False}}


def build_create_args(*, channel_id: str, text: str, due_at: str, metadata: Optional[dict] = None,
                      assets: Optional[list[dict]] = None) -> dict[str, Any]:
    """create_post arguments for a scheduled (customScheduled) post."""
    args: dict[str, Any] = {"channelId": channel_id, "schedulingType": "automatic",
                            "mode": "customScheduled", "dueAt": due_at, "text": text}
    if assets:
        args["assets"] = assets
    if metadata:
        args["metadata"] = metadata
    return args


def linkedin_video_assets(url: str) -> list[dict[str, Any]]:
    return [{"video": {"url": url}}]


# ---- channels, caps, dedup (network reads) ---------------------------------------

@dataclass(frozen=True)
class ChannelSpec:
    key: str
    label: str
    service: str
    type_: Optional[str]
    matches: Callable[[Channel], bool]
    account: str = "a"
    required: bool = True  # an optional channel that is not connected is reported as such, never an error


def linkedin_profile_name() -> str:
    """The personal profile's name in Buffer. SIB_BUFFER_LINKEDIN_PROFILE overrides the default."""
    return (os.environ.get(PROFILE_ENV) or "").strip() or DEFAULT_PROFILE_NAME


def _named(name: str) -> Callable[[Channel], bool]:
    return lambda c: c.name.strip().lower() == name


def _exact_name(name_fn: Callable[[], str]) -> Callable[[Channel], bool]:
    return lambda c: c.name.strip() == name_fn()


CHANNEL_SPECS: tuple[ChannelSpec, ...] = (
    ChannelSpec("youtube", "YouTube channel softwareinblue", "youtube", None, _named("softwareinblue")),
    ChannelSpec("linkedin_page", "LinkedIn page softwareinblue", "linkedin", "page", _named("softwareinblue")),
    ChannelSpec("linkedin_profile", "LinkedIn profile", "linkedin", "profile", _exact_name(linkedin_profile_name)),
    # Account b. Live listing 2026-12-10: instagram (business) and twitter (profile), both named softwareinblue.
    ChannelSpec("x", "X profile softwareinblue", "twitter", None, _named("softwareinblue"), account="b"),
    ChannelSpec("instagram", "Instagram softwareinblue", "instagram", None, _named("softwareinblue"), account="b"),
    # Not connected yet (the Facebook page is added to account b later): missing is reported, not an error. Matched by
    # name like the others: a page that is not the show's is not picked (it is reported as not connected).
    ChannelSpec("facebook", "Facebook page", "facebook", "page", _named("softwareinblue"), account="b",
                required=False),
)
CHANNEL_KEYS: tuple[str, ...] = tuple(s.key for s in CHANNEL_SPECS)


def account_of(channel_key: str) -> str:
    """The Buffer account a channel belongs to. Unknown channel is an error, never a default."""
    for spec in CHANNEL_SPECS:
        if spec.key == channel_key:
            return spec.account
    raise BufferError(f"unknown channel {channel_key!r}")


def record_key(channel_key: str, variant: str) -> str:
    """The ledger key of one clip post under clips[].links.buffer. Account a keeps the names recorded before the
    second account existed (linkedin_page_V); account b is prefixed (b_x_V), so the same channel key can never
    collide across accounts."""
    account = account_of(channel_key)
    prefix = "" if account == "a" else f"{account}_"
    return f"{prefix}{channel_key}_{variant}"


def resolve_org(client: BufferClient) -> tuple[str, dict[str, Any]]:
    """The one organization on the account, with its plan limits. Two organizations is refused as ambiguous.
    The id field is `organizationId` on account b's live answer and `id` in the fakes: both are read."""
    acct = client.get_account()
    orgs = acct.get("organizations") or []
    if len(orgs) != 1:
        raise ChannelError(f"expected exactly one Buffer organization, found {len(orgs)}")
    org = orgs[0]
    org_id = org.get("organizationId") or org.get("id")
    if not org_id:
        raise ChannelError("the Buffer organization has no id in the account answer")
    return org_id, org


def resolve_channels(client: BufferClient, org_id: str,
                     keys: Optional[tuple[str, ...]] = None) -> dict[str, Channel]:
    """Match each wanted channel by service, type and name. A missing required channel or an ambiguous match is an
    error naming the channel. A missing optional channel is left out of the result: the caller reports it as
    not connected (see not_connected)."""
    channels = client.list_channels(org_id)
    out: dict[str, Channel] = {}
    for spec in CHANNEL_SPECS:
        if keys and spec.key not in keys:
            continue
        found = [c for c in channels if c.service == spec.service
                 and (spec.type_ is None or c.type == spec.type_) and spec.matches(c)]
        if not found:
            if not spec.required:
                continue
            hint = f" (exact name {linkedin_profile_name()!r})" if spec.key == "linkedin_profile" else ""
            raise ChannelError(f"{spec.label}{hint} is not connected in Buffer (service {spec.service}); connect it "
                               "at publish.buffer.com and try again")
        if len(found) > 1:
            raise ChannelError(f"{spec.label} is ambiguous: {len(found)} Buffer channels match")
        if found[0].is_disconnected or found[0].is_locked:
            raise ChannelError(f"{spec.label} is disconnected or locked in Buffer; fix it at publish.buffer.com")
        out[spec.key] = found[0]
    return out


@dataclass(frozen=True)
class Capacity:
    cap: int
    scheduled: int
    earliest_due: Optional[str]  # dueAt of the soonest scheduled post: when a slot next frees

    @property
    def free(self) -> int:
        return self.cap - self.scheduled


def capacity(client: BufferClient, org_id: str, org: dict[str, Any]) -> Capacity:
    """Plan cap, scheduled count and the soonest scheduled dueAt. Read only."""
    cap = (org.get("limits") or {}).get("scheduledPosts")
    if cap is None:
        raise BufferRefused("the plan does not report a scheduledPosts cap; refusing to guess")
    scheduled = client.list_posts(org_id, status=["scheduled"])
    dues = sorted((n["dueAt"] for n in scheduled if n.get("dueAt")), key=_as_utc)
    return Capacity(cap=int(cap), scheduled=len(scheduled), earliest_due=dues[0] if dues else None)


def check_capacity(client: BufferClient, org_id: str, org: dict[str, Any], new_posts: int) -> Capacity:
    """Refuse when `new_posts` more would exceed the plan's scheduled-post cap. Says when a slot next frees."""
    cap = capacity(client, org_id, org)
    if new_posts > cap.free:
        when = (f"the soonest scheduled post goes out at {cap.earliest_due}, freeing a slot then"
                if cap.earliest_due else "no scheduled post has a dueAt to say when a slot frees")
        raise CapReached(f"this run needs {new_posts} slots; {cap.free} are free (cap {cap.cap}, "
                         f"{cap.scheduled} scheduled); {when}")
    return cap


def existing_post(client: BufferClient, org_id: str, *, channel_id: str, text: str, due_at: str,
                  media: str = "", strict: bool = False) -> Optional[dict[str, Any]]:
    """The node Buffer already holds for this post (any status, any age), or None. `strict` is for a rerun after a run
    that may have created the post: then media is ignored, because Buffer may have rewritten the URL, and only the
    channel, text and time decide."""
    due = _as_utc(due_at)
    recent = client.list_posts(org_id, channel_ids=[channel_id], due_at=(due - DEDUP_WINDOW, due + DEDUP_WINDOW))
    for node in recent:
        hit = (_same_text_and_time(node, channel_id=channel_id, text=text, due_at=due_at) if strict
               else same_post(node, channel_id=channel_id, text=text, due_at=due_at, media=media))
        if hit:
            return node
    return None


def check_not_duplicate(client: BufferClient, org_id: str, *, channel_id: str, text: str, due_at: str,
                        media: str = "", strict: bool = False) -> None:
    """Refuse when Buffer already holds the post (see existing_post)."""
    node = existing_post(client, org_id, channel_id=channel_id, text=text, due_at=due_at, media=media, strict=strict)
    if node is not None:
        raise DuplicatePost(f"a post with the same channel, text and time already exists "
                            f"(id {node.get('id')}, status {node.get('status')}); not creating another")


