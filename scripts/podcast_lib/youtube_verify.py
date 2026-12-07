"""Read-only pre-publish sanity check of a drafted YouTube video, through the YouTube Data API v3.

Run it after the video is uploaded and before clicking Publish: `python3 podcast.py verify-youtube EPISODE
--video-id ID`. It fetches the video (videos.list) and its comment state (commentThreads.list), reads the
thumbnail from the image host, and compares everything the API exposes with what the episode metadata says
it should be. The result is one PASS / FAIL / UNCHECKED line per field and a READY TO PUBLISH or NOT READY
banner. It never writes: every request goes through `GuardedHttp`, which only lets a GET to videos.list,
commentThreads.list or i.ytimg.com and the OAuth token refresh POST through.

Rules that keep it honest:
- UNCHECKED means the check could not read the value. For a required field it blocks READY unless the owner
  names the field with --allow-unchecked. UNCHECKED is never shown as PASS.
- Anything the API does not expose (notify subscribers, automatic chapters/places/concepts, Shorts remixing,
  comments "hold" mode) is listed in `UI_ONLY`; verify those by eye in YouTube Studio.
- Access tokens are scrubbed from every printed line and exception (`scrub`).

Auth (one-time setup in docs/podcast-youtube-verify.md): OAuth 2.0 installed-app flow with the owner's own
Google Cloud client, scope youtube.readonly, token in ~/.config/sib-youtube-api/token.json (mode 0600).
"""
from __future__ import annotations

import io
import json
import os
import re
import stat
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlencode, urlsplit

API_BASE = "https://www.googleapis.com/youtube/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
THUMB_HOST = "i.ytimg.com"
DEFAULT_CHANNEL_ID = "UC8qfPUKO_rPmtvuB4nV87rg"

DURATION_SLACK_S = 3
# dHash is 64 bits. Re-encoding (PNG -> YouTube's JPEG, resizing) moves a few bits; a different picture
# (YouTube's auto-picked frame) differs in about half. 10 of 64 separates the two with wide margin.
THUMB_HAMMING_MAX = 10
MAX_THUMB_BYTES = 10 * 1024 * 1024

# Studio category name (lower case) -> videos.list snippet.categoryId
CATEGORY_IDS = {
    "film & animation": "1", "autos & vehicles": "2", "music": "10", "pets & animals": "15", "sports": "17",
    "travel & events": "19", "gaming": "20", "people & blogs": "22", "comedy": "23", "entertainment": "24",
    "news & politics": "25", "howto & style": "26", "education": "27", "science & technology": "28",
    "nonprofits & activism": "29",
}
_CATEGORY_NAMES = {
    "1": "Film & Animation", "2": "Autos & Vehicles", "10": "Music", "15": "Pets & Animals", "17": "Sports",
    "19": "Travel & Events", "20": "Gaming", "22": "People & Blogs", "23": "Comedy", "24": "Entertainment",
    "25": "News & Politics", "26": "Howto & Style", "27": "Education", "28": "Science & Technology",
    "29": "Nonprofits & Activism",
}

# Settings the Data API does not return. They are checked by eye in Studio (the "Studio readback").
UI_ONLY = (
    "Publish to subscriptions feed and notify subscribers (Studio only)",
    "Automatic chapters (Studio only)",
    "Automatic places (Studio only)",
    "Automatic concepts (Studio only)",
    "Shorts remixing (Studio only)",
    "Comments 'hold potentially inappropriate' mode (only on/off is visible)",
)


class VerifyError(Exception):
    """The check could not run at all (no such video, API refused the request). Message is already scrubbed."""


class GuardError(Exception):
    """A request that is not on the read-only allowlist was attempted. This is a bug, never retried."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes = b""
    headers: dict = field(default_factory=dict)


HttpClient = Callable[..., HttpResponse]  # (method, url, headers, body=None) -> HttpResponse


# ---- scrubbing ------------------------------------------------------------------------------------

def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove known secret values and anything shaped like a credential from text before it is shown."""
    from .release.redact import redact
    out = str(text)
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "<redacted>")
    return redact(out)


def scrub_lines(text: str, secrets: Iterable[str] = ()) -> str:
    """scrub() per line: the shape scrubber cuts its input at 4096 characters, a whole report may be longer."""
    return "\n".join(scrub(line, secrets) for line in str(text).split("\n"))


def scrub_obj(obj: Any, secrets: Iterable[str] = ()) -> Any:
    """scrub() applied to every string inside a JSON-like structure."""
    if isinstance(obj, str):
        return scrub(obj, secrets)
    if isinstance(obj, dict):
        return {k: scrub_obj(v, secrets) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(v, secrets) for v in obj]
    return obj


# ---- read-only guard --------------------------------------------------------------------------------

def assert_read_only(method: str, url: str) -> None:
    u = urlsplit(url)
    ok = False
    if method == "GET" and u.scheme == "https":
        if u.netloc == "www.googleapis.com" and u.path in ("/youtube/v3/videos", "/youtube/v3/commentThreads"):
            ok = True
        elif u.netloc == THUMB_HOST:
            ok = True
    elif method == "POST" and url == TOKEN_URL:
        ok = True
    if not ok:
        raise GuardError(f"refusing {method} {u.scheme}://{u.netloc}{u.path}: only read-only YouTube requests are allowed")


class GuardedHttp:
    def __init__(self, inner: HttpClient):
        self._inner = inner

    def __call__(self, method: str, url: str, headers: Optional[dict] = None, body: Optional[bytes] = None) -> HttpResponse:
        assert_read_only(method, url)
        return self._inner(method, url, headers or {}, body)


# ---- expectations -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Expected:
    title: Optional[str]
    description: Optional[str]
    tags: tuple
    category: Optional[str]
    language: Optional[str]
    recorded_on: Optional[str]
    made_for_kids: bool
    age_restricted: bool
    altered_content: bool
    paid_promotion: bool
    license: str
    allow_embedding: bool
    comments: str
    visibility: str
    publish_at: Optional[str]
    duration_s: Optional[int]
    thumbnail: Optional[Path]
    channel_id: Optional[str]


@dataclass(frozen=True)
class Check:
    field: str
    status: str  # PASS | FAIL | UNCHECKED
    expected: Any
    actual: Any
    detail: str = ""
    required: bool = True


@dataclass
class Report:
    checks: list
    allow_unchecked: tuple = ()
    ui_only: tuple = UI_ONLY

    @property
    def ready(self) -> bool:
        for c in self.checks:
            if not c.required or c.status == "PASS":
                continue
            if c.status == "UNCHECKED" and c.field in self.allow_unchecked:
                continue
            return False
        return True

    def blocking(self) -> list:
        return [c for c in self.checks if c.required and c.status != "PASS"
                and not (c.status == "UNCHECKED" and c.field in self.allow_unchecked)]

    def to_json(self, *, episode: Any, video_id: str) -> dict:
        return {
            "episode": str(episode), "video_id": video_id, "ready": self.ready,
            "checks": [{"field": c.field, "status": c.status, "required": c.required,
                        "expected": _jsonable(c.expected), "actual": _jsonable(c.actual), "detail": c.detail}
                       for c in self.checks],
            "ui_only": list(self.ui_only),
        }

    def render(self) -> str:
        width = max(len(c.field) for c in self.checks)
        lines = []
        for c in self.checks:
            opt = "" if c.required else " (info)"
            lines.append(f"{c.status:<9} {c.field:<{width}}  {c.detail}{opt}")
        lines.append("")
        lines.append("Not exposed by the API, verify by eye in YouTube Studio:")
        lines += [f"  - {u}" for u in self.ui_only]
        lines.append("")
        if self.ready:
            lines.append("READY TO PUBLISH (every required API check passed; still read the Studio-only list above)")
        else:
            names = ", ".join(f"{c.field} {c.status}" for c in self.blocking())
            lines.append(f"NOT READY: {names}")
        return "\n".join(lines)


def _jsonable(v: Any) -> Any:
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return str(v)


# ---- comparison helpers -----------------------------------------------------------------------------

def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def norm_title(s: str) -> str:
    return " ".join(_nfkc(s).split())


def norm_description(s: str) -> str:
    """NFKC, CRLF -> LF, trailing blanks per line trimmed, runs of blanks inside a line collapsed, ends trimmed.
    Paragraph breaks are kept: a lost blank line is a real difference."""
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in _nfkc(s).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def _lang_norm(tag: Optional[str]) -> str:
    return (tag or "").strip().replace("_", "-").lower()


def language_equivalent(want: Optional[str], have: Optional[str]) -> bool:
    """en-US matches en-US, en and EN_us; en matches en-US. When both carry more than the primary subtag they
    must be equal (en-US vs en-GB differ). Primary subtags are compared whole (en is not eng)."""
    w, h = _lang_norm(want), _lang_norm(have)
    if not w or not h:
        return False
    wp, hp = w.split("-"), h.split("-")
    if wp[0] != hp[0]:
        return False
    if len(wp) == 1 or len(hp) == 1:
        return True
    return w == h


def _parse_instant(text: str) -> datetime:
    t = text.strip()
    if t.endswith(("Z", "z")):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_iso_duration(text: str) -> Optional[int]:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?", text or "")
    if not m or text in ("P", "PT"):
        return None
    d, h, mi, s = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + round(float(s or 0))


def _first_diff(a: str, b: str) -> str:
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    lo = max(0, i - 15)
    return (f"first difference at index {i}: expected ...{a[lo:i + 15]!r} but YouTube has ...{b[lo:i + 15]!r} "
            f"(expected {len(a)} chars, YouTube {len(b)})")


# ---- the checks -------------------------------------------------------------------------------------

def _pass(f, exp, act, detail="", required=True):
    return Check(f, "PASS", exp, act, detail or f"{act}", required)


def _fail(f, exp, act, detail, required=True):
    return Check(f, "FAIL", exp, act, detail, required)


def _unchecked(f, exp, why, required=True):
    return Check(f, "UNCHECKED", exp, None, why, required)


def _eq(f, exp, act, label: str):
    if act == exp:
        return _pass(f, exp, act, f"{label}={act!r}")
    return _fail(f, exp, act, f"{label}={act!r}, expected {exp!r}")


def _dig(d: dict, *path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _bool_flag(f, exp: bool, value, label: str, absent_means: Optional[bool] = None):
    if value is None:
        if absent_means is None:
            return _unchecked(f, exp, f"{label} is not in the API response, so it cannot be confirmed; check it in Studio")
        value = absent_means
    return _eq(f, exp, value, label)


def _check_language(exp: Expected, snippet: dict) -> Check:
    if not exp.language:
        return _unchecked("language", None, "metadata has no youtube.language")
    problems, shown = [], []
    for key in ("defaultLanguage", "defaultAudioLanguage"):
        have = snippet.get(key)
        shown.append(f"{key}={have!r}")
        if not have:
            problems.append(f"{key} is not set")
        elif not language_equivalent(exp.language, have):
            problems.append(f"{key}={have!r} is not {exp.language!r}")
    detail = ", ".join(shown) + f" (expected {exp.language})"
    return _fail("language", exp.language, shown, "; ".join(problems) + "; " + detail) if problems \
        else _pass("language", exp.language, shown, detail)


def _check_recording(exp: Expected, rec: Optional[str]) -> Check:
    if not exp.recorded_on:
        return _unchecked("recording_date", None, "metadata has no episode.recorded_on (intake asks for it)")
    if not rec:
        return _fail("recording_date", exp.recorded_on, None, f"no recording date set on the video, expected {exp.recorded_on}")
    try:
        got = _parse_instant(rec).astimezone(timezone.utc).date()
    except ValueError:
        return _fail("recording_date", exp.recorded_on, rec, f"unparseable recordingDate {rec!r}, expected {exp.recorded_on}")
    want = date.fromisoformat(exp.recorded_on)
    # Studio stores the chosen day as midnight UTC, so the UTC date is the day the owner picked: compared exactly,
    # no one-day timezone slack (a slack would hide the very off-by-one this check exists to catch).
    if got == want:
        return _pass("recording_date", exp.recorded_on, rec, f"recordingDate={rec} (UTC date {got}) matches {want}")
    return _fail("recording_date", exp.recorded_on, rec, f"recordingDate={rec} is UTC date {got}, expected {want}")


def _check_publish_at(exp: Expected, status: dict) -> Check:
    have = status.get("publishAt")
    if exp.publish_at is None:
        if have:
            return _fail("publish_at", None, have, f"video is scheduled (publishAt={have}) but the metadata expects no schedule")
        return _pass("publish_at", None, None, "no schedule, as expected")
    if not have:
        return _fail("publish_at", exp.publish_at, None, f"expected a schedule at {exp.publish_at} but the video has no publishAt")
    try:
        same = _parse_instant(exp.publish_at) == _parse_instant(have)
    except ValueError:
        return _fail("publish_at", exp.publish_at, have, f"unparseable publishAt {have!r}")
    if same:
        return _pass("publish_at", exp.publish_at, have, f"publishAt={have} is the expected instant")
    return _fail("publish_at", exp.publish_at, have, f"publishAt={have} differs from expected {exp.publish_at}")


def _check_tags(exp: Expected, snippet: dict) -> Check:
    want = {_nfkc(t).strip().lower() for t in exp.tags}
    got_list = snippet.get("tags") or []
    got = {_nfkc(t).strip().lower() for t in got_list}
    if want == got:
        return _pass("tags", list(exp.tags), got_list, f"{len(got)} tags match")
    parts = []
    if want - got:
        parts.append(f"missing on YouTube: {sorted(want - got)}")
    if got - want:
        parts.append(f"unexpected on YouTube: {sorted(got - want)}")
    return _fail("tags", list(exp.tags), got_list, "; ".join(parts))


def _check_category(exp: Expected, snippet: dict) -> Check:
    if not exp.category:
        return _unchecked("category", None, "metadata has no youtube.category")
    want_id = CATEGORY_IDS.get(norm_title(exp.category).lower())
    if want_id is None:
        return _unchecked("category", exp.category, f"category {exp.category!r} is not in the known category table")
    have = snippet.get("categoryId")
    shown = f"{have} ({_CATEGORY_NAMES.get(have, 'unknown category')})"
    if have == want_id:
        return _pass("category", exp.category, shown, f"categoryId={shown}")
    return _fail("category", exp.category, shown, f"categoryId={shown}, expected {want_id} ({exp.category})")


def _check_duration(exp: Expected, iso: Optional[str]) -> Check:
    if exp.duration_s is None:
        return _unchecked("duration", None, "metadata has no episode.duration")
    got = parse_iso_duration(iso or "")
    if got is None:
        return _fail("duration", exp.duration_s, iso, f"unreadable duration {iso!r}")
    if abs(got - exp.duration_s) <= DURATION_SLACK_S:
        return _pass("duration", exp.duration_s, got, f"{iso} = {got}s, expected {exp.duration_s}s (+/-{DURATION_SLACK_S}s)")
    return _fail("duration", exp.duration_s, got, f"{iso} = {got}s but expected {exp.duration_s}s (+/-{DURATION_SLACK_S}s)")


def _dhash(data: bytes) -> int:
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("L").resize((9, 8), Image.LANCZOS)
    px = list(img.tobytes())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
    return bits


def _check_thumbnail(exp: Expected, snippet: dict, http: HttpClient) -> Check:
    by_eye = ("verify by eye: open the video in Studio (Details > Thumbnail) and compare it with "
              f"{exp.thumbnail}")
    if exp.thumbnail is None:
        return _unchecked("thumbnail", None, "no local thumbnail path to compare with; " + by_eye)
    thumbs = [t for t in (snippet.get("thumbnails") or {}).values() if isinstance(t, dict) and t.get("url")]
    if not thumbs:
        return _unchecked("thumbnail", str(exp.thumbnail), "the API lists no thumbnail URL; " + by_eye)
    best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
    try:
        resp = http("GET", best["url"], {})
    except GuardError:
        raise
    except Exception as e:  # network failure
        return _unchecked("thumbnail", str(exp.thumbnail), f"thumbnail not fetchable ({type(e).__name__}); " + by_eye)
    if resp.status != 200 or not resp.body or len(resp.body) > MAX_THUMB_BYTES:
        return _unchecked("thumbnail", str(exp.thumbnail), f"thumbnail not fetchable (HTTP {resp.status}); " + by_eye)
    try:
        local = Path(exp.thumbnail).read_bytes()
        d = bin(_dhash(local) ^ _dhash(resp.body)).count("1")
    except Exception as e:  # missing file, not an image, Pillow absent
        return _unchecked("thumbnail", str(exp.thumbnail), f"cannot compare images ({type(e).__name__}); " + by_eye)
    if d <= THUMB_HAMMING_MAX:
        return _pass("thumbnail", str(exp.thumbnail), d, f"dHash distance {d} of 64 (max {THUMB_HAMMING_MAX})")
    return _fail("thumbnail", str(exp.thumbnail), d,
                 f"dHash distance {d} of 64 exceeds {THUMB_HAMMING_MAX}: the custom thumbnail is not the one on the video")


def _api_reasons(body: bytes) -> list:
    try:
        errs = (json.loads(body.decode("utf-8", "replace")).get("error") or {}).get("errors") or []
        return [e.get("reason") for e in errs if isinstance(e, dict)]
    except (ValueError, AttributeError):
        return []


def _check_comments(exp: Expected, video_id: str, http: HttpClient, headers: dict) -> Check:
    url = f"{API_BASE}/commentThreads?" + urlencode({"part": "id", "videoId": video_id, "maxResults": 1})
    try:
        resp = http("GET", url, headers)
    except GuardError:
        raise
    except Exception as e:
        return _unchecked("comments", exp.comments, f"commentThreads.list failed ({type(e).__name__}); check Comments in Studio")
    disabled = resp.status == 403 and "commentsDisabled" in _api_reasons(resp.body)
    if resp.status == 200:
        if exp.comments == "off":
            return _fail("comments", "off", "on", "comments are ON (commentThreads.list answered 200) but the metadata expects off")
        if exp.comments == "hold":
            return _unchecked("comments", "hold", "comments are on; the 'hold potentially inappropriate' mode is not visible "
                              "through the API, check it in Studio")
        return _pass("comments", "on", "on", "comments are on")
    if disabled:
        if exp.comments == "off":
            return _pass("comments", "off", "off", "comments are off (HTTP 403 commentsDisabled)")
        return _fail("comments", exp.comments, "off", f"comments are OFF (403 commentsDisabled) but the metadata expects {exp.comments}")
    reasons = ",".join(r for r in _api_reasons(resp.body) if r) or "no reason given"
    return _unchecked("comments", exp.comments, f"could not tell: commentThreads.list answered HTTP {resp.status} {reasons}; "
                      "check Comments in Studio")


def check_video(exp: Expected, video_id: str, http: HttpClient, access_token: str,
                allow_unchecked: Iterable[str] = ()) -> Report:
    """Fetch the video and compare it with `exp`. Raises VerifyError when the video cannot be fetched."""
    guarded = http if isinstance(http, GuardedHttp) else GuardedHttp(http)
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    url = f"{API_BASE}/videos?" + urlencode({
        "part": "snippet,status,recordingDetails,contentDetails,localizations", "id": video_id})
    resp = guarded("GET", url, headers)
    if resp.status != 200:
        msg = ""
        try:
            msg = str((json.loads(resp.body.decode("utf-8", "replace")).get("error") or {}).get("message", ""))[:200]
        except (ValueError, AttributeError):
            pass
        raise VerifyError(scrub(f"videos.list answered HTTP {resp.status}: {msg}", [access_token]))
    try:
        items = json.loads(resp.body.decode("utf-8")).get("items") or []
    except ValueError:
        raise VerifyError("videos.list returned something that is not JSON")
    if not items:
        raise VerifyError(f"no video with id {video_id} is visible to this Google account (wrong id, or another channel)")
    v = items[0]
    sn, st = v.get("snippet") or {}, v.get("status") or {}
    cd = v.get("contentDetails") or {}
    rec = (v.get("recordingDetails") or {}).get("recordingDate")
    checks: list = []
    add = checks.append

    # channel
    if exp.channel_id:
        add(_eq("channel", exp.channel_id, sn.get("channelId"), "snippet.channelId"))
    else:
        add(_unchecked("channel", None, "no channel id configured (set SIB_YOUTUBE_CHANNEL)"))
    # text
    if exp.title is None:
        add(_unchecked("title", None, "metadata has no title"))
    elif norm_title(sn.get("title") or "") == norm_title(exp.title):
        add(_pass("title", exp.title, sn.get("title"), f"title matches ({len(exp.title)} chars)"))
    else:
        add(_fail("title", exp.title, sn.get("title"), f"title is {sn.get('title')!r}, expected {exp.title!r}"))
    if exp.description is None:
        add(_unchecked("description", None, "metadata has no description"))
    else:
        a, b = norm_description(exp.description), norm_description(sn.get("description") or "")
        add(_pass("description", None, None, f"description matches ({len(a)} chars)") if a == b
            else _fail("description", None, None, _first_diff(a, b)))
    add(_check_category(exp, sn))
    add(_check_language(exp, sn))
    add(_check_tags(exp, sn))
    add(_check_recording(exp, rec))
    # audience and disclosure
    sd, mk = st.get("selfDeclaredMadeForKids"), st.get("madeForKids")
    if sd is None or mk is None:
        missing = "selfDeclaredMadeForKids" if sd is None else "madeForKids"
        add(_unchecked("made_for_kids", exp.made_for_kids, f"{missing} is not in the API response; check Audience in Studio"))
    elif sd == exp.made_for_kids and mk == exp.made_for_kids:
        add(_pass("made_for_kids", exp.made_for_kids, [sd, mk], f"selfDeclaredMadeForKids={sd} madeForKids={mk}"))
    else:
        add(_fail("made_for_kids", exp.made_for_kids, [sd, mk],
                  f"selfDeclaredMadeForKids={sd} madeForKids={mk}, expected both {exp.made_for_kids}"))
    rating = _dig(cd, "contentRating", "ytRating")
    restricted = rating == "ytAgeRestricted"
    add(_pass("age_restriction", exp.age_restricted, restricted, f"ytRating={rating!r}") if restricted == exp.age_restricted
        else _fail("age_restriction", exp.age_restricted, restricted, f"ytRating={rating!r}, expected age_restricted={exp.age_restricted}"))
    add(_bool_flag("ai_disclosure", exp.altered_content, st.get("containsSyntheticMedia"), "containsSyntheticMedia"))
    add(_bool_flag("paid_promotion", exp.paid_promotion,
                   _dig(st, "paidProductPlacementDetails", "hasPaidProductPlacement"),
                   "hasPaidProductPlacement", absent_means=False))
    want_license = {"youtube": "youtube", "creative_commons": "creativeCommon"}.get(exp.license, exp.license)
    add(_eq("license", want_license, st.get("license"), "status.license"))
    add(_bool_flag("embeddable", exp.allow_embedding, st.get("embeddable"), "status.embeddable"))
    add(_bool_flag("public_stats", True, st.get("publicStatsViewable"), "status.publicStatsViewable"))
    # visibility, state
    add(_eq("privacy", exp.visibility, st.get("privacyStatus"), "status.privacyStatus"))
    add(_check_publish_at(exp, st))
    add(_eq("upload_status", "processed", st.get("uploadStatus"), "status.uploadStatus"))
    bad = {k: st[k] for k in ("failureReason", "rejectionReason") if st.get(k)}
    add(_fail("processing_errors", None, bad, "; ".join(f"{k}={val}" for k, val in bad.items())) if bad
        else _pass("processing_errors", None, None, "no failureReason or rejectionReason"))
    deff = cd.get("definition")
    if deff is None:
        add(_unchecked("definition", "hd", "contentDetails.definition not reported yet (still processing?)", required=False))
    elif deff == "hd":
        add(_pass("definition", "hd", deff, "definition=hd", required=False))
    else:
        add(_fail("definition", "hd", deff, f"definition={deff!r}, expected 'hd' (HD may still be processing)", required=False))
    add(_check_duration(exp, cd.get("duration")))
    live = sn.get("liveBroadcastContent")
    add(_unchecked("live_broadcast", "none", "snippet.liveBroadcastContent is missing") if live is None
        else _eq("live_broadcast", "none", live, "liveBroadcastContent"))
    add(_check_thumbnail(exp, sn, guarded))
    add(_check_comments(exp, video_id, guarded, headers))
    return Report(checks, tuple(allow_unchecked))


# ---- auth: OAuth 2.0 installed-app flow, read-only scope ---------------------------------------------

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_PATH = Path.home() / ".config" / "sib-youtube-api" / "token.json"
CLIENT_ENV = "SIB_YOUTUBE_OAUTH_CLIENT"
REFRESH_MARGIN_S = 60

SETUP_STEPS = f"""One-time setup (about 10 minutes, in your own Google account):
  1. Create a Google Cloud project at https://console.cloud.google.com/ (any name).
  2. APIs & Services > Library: enable "YouTube Data API v3".
  3. APIs & Services > OAuth consent screen: User type External, publishing status Testing, and add your own
     Google account (the one that owns the YouTube channel) as a test user.
  4. APIs & Services > Credentials > Create credentials > OAuth client ID, application type "Desktop app".
     Download the JSON.
  5. Keep that JSON outside the repository and export {CLIENT_ENV}=/absolute/path/to/client_secret.json
  6. Run, in a terminal you are sitting at: python3 -m scripts.podcast_lib.youtube_verify login
     (a browser opens a consent page for the read-only scope {SCOPE}; approve it).
The token is stored in {TOKEN_PATH} (mode 0600). Tokens in Testing mode expire after 7 days: run login again."""


class AuthSetupError(Exception):
    """The verifier cannot authenticate; the message says what to do. Never contains a token."""


def _setup_error(headline: str) -> AuthSetupError:
    return AuthSetupError(f"{headline}\n{SETUP_STEPS}")


def load_token(path: Path = TOKEN_PATH) -> dict:
    """Read the token file after refusing a symlink, a non-regular file, a file of another user, or one that
    group/world can read."""
    path = Path(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise _setup_error(f"No YouTube API token at {path}.")
    except OSError as e:
        raise AuthSetupError(f"cannot read the token file {path}: {e.strerror}")
    if stat.S_ISLNK(st.st_mode):
        raise AuthSetupError(f"{path} is a symlink; refusing to read a token through it. Remove it and run login.")
    if not stat.S_ISREG(st.st_mode):
        raise AuthSetupError(f"{path} is not a regular file; refusing it.")
    if st.st_uid != os.getuid():
        raise AuthSetupError(f"{path} is owned by another user; refusing it.")
    if st.st_mode & 0o077:
        raise AuthSetupError(f"{path} is readable by group/others (mode {stat.S_IMODE(st.st_mode):o}); refusing it. "
                             f"Fix with: chmod 600 {path}")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            data = json.loads(f.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        raise AuthSetupError(f"{path} is not a valid token file; run login again.")
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) \
            or not isinstance(data.get("refresh_token"), str):
        raise AuthSetupError(f"{path} lacks an access or refresh token; run login again.")
    return data


def save_token(path: Path, data: dict) -> None:
    """Atomic 0600 write (temp file in the same 0700 directory, fsync, rename). Refuses a symlink target."""
    path = Path(path)
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700)
        os.chmod(parent, 0o700)
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise AuthSetupError(f"{path} is a symlink; refusing to write a token through it.")
    except FileNotFoundError:
        pass
    tmp = parent / f".{path.name}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(data).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_client(client_path: Optional[Path] = None) -> tuple:
    """(client_id, client_secret) from the owner's downloaded 'Desktop app' JSON; never from the repo."""
    raw = client_path if client_path is not None else os.environ.get(CLIENT_ENV, "").strip()
    if not raw:
        raise _setup_error(f"{CLIENT_ENV} is not set.")
    try:
        data = json.loads(Path(raw).read_text(encoding="utf-8"))
        inst = data["installed"]
        return str(inst["client_id"]), str(inst["client_secret"])
    except (OSError, ValueError, KeyError, TypeError):
        raise _setup_error(f"{CLIENT_ENV} does not point at a readable 'Desktop app' OAuth client JSON.")


def _form(params: dict) -> bytes:
    return urlencode(params).encode("ascii")


_FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded"}


def _token_error(what: str, resp: HttpResponse, secrets: Iterable[str]) -> AuthSetupError:
    code = ""
    try:
        code = str(json.loads(resp.body.decode("utf-8", "replace")).get("error", ""))[:60]
    except (ValueError, AttributeError):
        pass
    return AuthSetupError(scrub(f"{what} failed (HTTP {resp.status} {code}); run login again: "
                                "python3 -m scripts.podcast_lib.youtube_verify login", secrets))


def get_access_token(http: HttpClient, token_path: Path = TOKEN_PATH, client_path: Optional[Path] = None,
                     now: Callable[[], float] = None) -> str:
    """The stored access token, refreshed (POST to the token endpoint) when it expires within a minute."""
    import time
    clock = now or time.time
    tok = load_token(token_path)
    if float(tok.get("expires_at", 0)) > clock() + REFRESH_MARGIN_S:
        return tok["access_token"]
    cid, csecret = load_client(client_path)
    secrets_ = [tok["access_token"], tok["refresh_token"], csecret]
    resp = GuardedHttp(http)("POST", TOKEN_URL, _FORM_HEADERS, _form({
        "grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
        "client_id": cid, "client_secret": csecret}))
    if resp.status != 200:
        raise _token_error("token refresh", resp, secrets_)
    try:
        body = json.loads(resp.body.decode("utf-8"))
        access = str(body["access_token"])
        ttl = float(body.get("expires_in", 3600))
    except (ValueError, KeyError, TypeError):
        raise AuthSetupError("token refresh returned an unreadable answer; run login again.")
    tok.update({"access_token": access, "expires_at": clock() + ttl})
    if isinstance(body.get("refresh_token"), str):
        tok["refresh_token"] = body["refresh_token"]
    save_token(token_path, tok)
    return access


class LoopbackListener:
    """Receives Google's redirect on 127.0.0.1 (random port) during login. Not used by tests."""

    def __init__(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.parse import parse_qs
        outer = self
        self.params: Optional[dict] = None

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                q = parse_qs(urlsplit(self.path).query)
                body = b"Done. You can close this tab and return to the terminal."
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                if "code" in q or "error" in q:
                    outer.params = q

            def log_message(self, *a):  # keep the code out of any log line
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.redirect_uri = f"http://127.0.0.1:{self._server.server_address[1]}"

    def wait_for_redirect(self, timeout: float) -> dict:
        import time
        deadline = time.monotonic() + timeout
        self._server.timeout = 5
        while self.params is None and time.monotonic() < deadline:
            self._server.handle_request()
        if self.params is None:
            raise AuthSetupError("timed out waiting for the Google consent redirect; run login again.")
        return self.params

    def close(self) -> None:
        self._server.server_close()


def login(http: HttpClient, client_path: Optional[Path] = None, token_path: Path = TOKEN_PATH, *,
          open_url: Callable[[str], Any] = None, listener: Any = None, now: Callable[[], float] = None,
          timeout: float = 300) -> None:
    """Owner-run, interactive: open the consent page, receive the code on loopback, exchange it (PKCE) and
    store the token. Prints the consent URL only; never a code or a token."""
    import base64
    import hashlib
    import secrets as _secrets
    import time
    import webbrowser
    clock = now or time.time
    opener = open_url or webbrowser.open
    cid, csecret = load_client(client_path)
    listener = listener or LoopbackListener()
    verifier = _secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = _secrets.token_urlsafe(24)
    url = AUTH_URL + "?" + urlencode({
        "client_id": cid, "redirect_uri": listener.redirect_uri, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Opening the Google consent page (read-only YouTube access). If no browser opens, visit:")
    print(url)
    try:
        opener(url)
        params = listener.wait_for_redirect(timeout)
    finally:
        listener.close()
    if "error" in params:
        raise AuthSetupError(f"Google reported {scrub(str(params['error'][0])[:60])}; no token stored.")
    if params.get("state", [""])[0] != state:
        raise AuthSetupError("the redirect carried the wrong state value; no token stored.")
    code = params.get("code", [""])[0]
    resp = GuardedHttp(http)("POST", TOKEN_URL, _FORM_HEADERS, _form({
        "grant_type": "authorization_code", "code": code, "redirect_uri": listener.redirect_uri,
        "client_id": cid, "client_secret": csecret, "code_verifier": verifier}))
    if resp.status != 200:
        raise _token_error("code exchange", resp, [code, csecret, verifier])
    try:
        body = json.loads(resp.body.decode("utf-8"))
        data = {"access_token": str(body["access_token"]), "expires_at": clock() + float(body.get("expires_in", 3600)),
                "scope": str(body.get("scope", SCOPE))}
    except (ValueError, KeyError, TypeError):
        raise AuthSetupError("code exchange returned an unreadable answer; no token stored.")
    if not isinstance(body.get("refresh_token"), str):
        raise AuthSetupError("Google returned no refresh token (revoke the app at "
                             "https://myaccount.google.com/permissions and run login again); no token stored.")
    data["refresh_token"] = body["refresh_token"]
    save_token(token_path, data)
    print(f"Token stored in {token_path} (mode 0600). You can now run: python3 podcast.py verify-youtube EPISODE --video-id ID")


# ---- the real HTTP client -----------------------------------------------------------------------------

def urllib_http(method: str, url: str, headers: Optional[dict] = None, body: Optional[bytes] = None) -> HttpResponse:
    """stdlib client: 30 s timeout, redirects are not followed (a 3xx is returned as is), body capped."""
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=30) as r:
            return HttpResponse(r.status, r.read(MAX_THUMB_BYTES + 1), dict(r.headers))
    except urllib.error.HTTPError as e:
        return HttpResponse(e.code, e.read(65536), dict(e.headers or {}))


def main(argv: Optional[list] = None) -> int:
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["login"]:
        print("usage: python3 -m scripts.podcast_lib.youtube_verify login   (owner-run, interactive)\n\n" + SETUP_STEPS)
        return 2
    try:
        login(urllib_http)
    except AuthSetupError as e:
        print(scrub(str(e)), file=sys.stderr)
        return 75
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
