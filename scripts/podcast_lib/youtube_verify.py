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
import re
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
