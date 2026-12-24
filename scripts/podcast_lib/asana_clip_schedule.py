"""Schedule every podcast clip on every platform it can go to, one clip per weekday, oldest first.

    python3 -m scripts.podcast_lib.asana_tracking schedule-clips --start 2026-12-18 --keep-dates 42:11-20 [--apply]

Extends asana_tracking (same Remote, Task/Action planner, execute() and write log). One parent task per clip
("Post Episode 42 clip 11", marker `[sib-key: ep42/clip11]`) is reused when it exists, never duplicated. Parents are
created in, and left in, "Needs approval": the owner approves by moving one to "Scheduled", which this tool never
does and never touches. Nothing here posts anywhere.

Per clip the V-only subtask set is: media on the public host (`drive`), then one subtask per platform that still
needs the clip: `yt-v` (YouTube Short), `li-co-v` (LinkedIn COMPANY page; never a personal profile), `x-v`,
`ig-v` (Instagram Reel), `fb-v` (Facebook Reel), and `verify`. A platform where the clip is already posted gets no
subtask (so nothing double-posts); where it is unclear, the subtask is created and says "verify not already posted
before posting" and the POSTING INFO status line makes Maggie's planner hand it to the owner.

File per platform: YouTube/LinkedIn use the full V clip; Instagram too unless it is over 300 MB or 900 s, then its _90s cut; X uses the _140s cut if there is one, else the
_90s cut, else the full clip when it is 140 s or less; Facebook uses the _90s cut, else the full clip when 90 s or less.
A platform whose file does not fit gets no subtask; the notes say why. TikTok is not connected.

Dates: weekdays only, from --start, skipping US federal holidays and any day a kept-date clip already occupies.
--last-episodes 33,34 schedules those episodes after every other clip (in episode order), so they take the days after
the current last date. --reslot 30:3 moves one clip (never an approved one) to the next free weekday after its own
date; the others flow around it.
Time of day is 07:00 America/New_York (DEFAULT, marked so), sent as due_at like the existing clip tasks (Maggie
reads due_at; Asana derives due_on from it).
"""
from __future__ import annotations

import csv
import json
import re
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, TextIO

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import clip_quote_gate
from scripts.podcast_lib.asana_client import ENV_PATH, AsanaClient
from scripts.podcast_lib.release.timeutil import SHOW_ZONE

PLATFORMS = ("youtube", "linkedin_page", "x", "instagram", "facebook")
SLUG = {"youtube": "yt-v", "linkedin_page": "li-co-v", "x": "x-v", "instagram": "ig-v", "facebook": "fb-v"}
LABEL = {"youtube": "YouTube", "linkedin_page": "LinkedIn company page", "x": "X", "instagram": "Instagram",
         "facebook": "Facebook"}
HEAD = {"youtube": "YouTube: softwareinblue channel",
        "linkedin_page": "LinkedIn: SIB company page 'softwareinblue' ONLY (not the personal profile)",
        "x": "X: @softwareinblue (vertical only)", "instagram": "Instagram: softwareinblue, Reel (vertical only)",
        "facebook": "Facebook: 'Can I get that software in blue?' page, Reel (vertical only)"}
ACCOUNT = {"youtube": "Buffer account A, API key env var CHAD_TINDEL_NET_BUFFER_API_KEY",
           "linkedin_page": "Buffer account A, API key env var CHAD_TINDEL_NET_BUFFER_API_KEY",
           "x": "Buffer account B, API key env var CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY",
           "instagram": "Buffer account B, API key env var CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY",
           "facebook": "Buffer account B, API key env var CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY"}
BUFFER_SERVICE = {"youtube": "youtube", "linkedin_page": "linkedin", "x": "twitter", "instagram": "instagram",
                  "facebook": "facebook"}
BUFFER_ACCOUNT = {"youtube": "A", "linkedin_page": "A", "x": "B", "instagram": "B", "facebook": "B"}
BUFFER_KEYS = {"A": "CHAD_TINDEL_NET_BUFFER_API_KEY", "B": "CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY"}
SECTION_HEADS = (("YouTube", "youtube"), ("LinkedIn", "linkedin_page"), ("X:", "x"),
                 ("Instagram", "instagram"), ("Facebook", "facebook"))
MAX_SECONDS = {"facebook": 90, "x": 140, "instagram": 900}      # Maggie's server.py limits
MAX_MB = {"instagram": 300}                   # 300 MB Instagram limit in server.py (X allows 512 MB)
NEW_SECTION = "Needs approval"
V_SUBTASK_NAMES = {
    "drive": "Put SIB_E{ep}_clip{n}V (and the _90s/_140s cuts used) on the public media host, world-readable",
    "yt-v": "Schedule vertical YouTube video for E{ep} clip {n} (Short if 3 min or under)",
    "yt-h": "Schedule horizontal YouTube video for E{ep} clip {n}",
    "li-co-v": "Schedule vertical LinkedIn post (company page) for E{ep} clip {n}",
    "x-v": "Schedule vertical X post for E{ep} clip {n}",
    "ig-v": "Schedule vertical Instagram Reel for E{ep} clip {n}",
    "fb-v": "Schedule vertical Facebook Reel for E{ep} clip {n}",
    "verify": "Verify every post URL is recorded on its subtask",
    "yt-verify": "Verify YouTube clip for E{ep} clip {n} is public",   # LAST: only verify-public completes it
}
VERIFY_FLAG = "VERIFY NOT ALREADY POSTED BEFORE POSTING"
MEDIA_PENDING = ("(not yet on the media host - needs maggie/media-sib/push.sh or sib_add_media before this "
                 "can schedule)")
POSTING_START = "=== POSTING INFO"
POSTING_END = "=== END POSTING INFO ==="
GENERATED_MARK = "clip schedule) ==="                 # in the POSTING INFO header this tool writes
KEPT_MARK = "unchanged by the clip schedule."          # says YouTube / LinkedIn sections were left as they were
RULE_RE = re.compile(r"^Scheduled [^\n]*rule:[^\n]*$", re.M)
STATUS_URL_RE = re.compile(r"(?:twitter|x)\.com/\w+/status/\d+")
LINKEDIN_POST_RE = re.compile(r"linkedin\.com/(?:feed/update|posts)/")
KEY_RE = re.compile(r"\[sib-key: ep(\d+)/clip(\d+)\]")


class ScheduleError(at.TrackingError):
    """A refusal or a bad input."""


# ---- inputs -----------------------------------------------------------------

MIB = 1.048576      # the inventory and short manifests give size_MB in MiB; Maggie's limits are decimal MB


@dataclass(frozen=True)
class ClipFile:
    name: str
    seconds: float
    mb: float
    resolution: str = "1080x1920"


@dataclass
class Clip:
    ep: int
    n: int
    v: ClipFile
    v90: Optional[ClipFile] = None
    v140: Optional[ClipFile] = None
    excerpt: str = ""


def read_inventory(path: Path) -> dict[tuple[int, int], ClipFile]:
    """The V clip per (episode, clip) from the NAS inventory. The same clip may be listed twice (E46)."""
    out: dict[tuple[int, int], ClipFile] = {}
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            key = (int(r["episode"]), int(r["clip"]))
            f = ClipFile(Path(r["file_path"]).name, float(r["duration_s"]), float(r["size_MB"]) * MIB,
                         r.get("resolution") or "1080x1920")
            if key in out and out[key] != f:
                raise ScheduleError(f"inventory lists E{key[0]} clip {key[1]} twice with different data")
            out[key] = f
    return out


def read_variants(root: Path, episodes: Sequence[int]) -> dict[tuple[int, int], dict[str, tuple[ClipFile, str]]]:
    """_90s / _140s cuts from <root>/Episode<N>/short/manifest.csv: (episode, clip) -> {"90s": (file, excerpt)}."""
    out: dict[tuple[int, int], dict[str, tuple[ClipFile, str]]] = {}
    for ep in episodes:
        path = root / f"Episode{ep}" / "short" / "manifest.csv"
        if not path.is_file():
            continue
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                variant = r["variant"]
                if variant not in ("90s", "140s"):
                    raise ScheduleError(f"{path}: unknown variant {variant!r}")
                excerpt = ""
                if r.get("first_sentence"):
                    excerpt = f'starts "{r["first_sentence"].strip()}"; ends "{(r.get("last_sentence") or "").strip()}"'
                num = re.fullmatch(r"(?:clip)?(\d+)V?", r["clip"].strip())   # E37 writes clip1V
                if not num:
                    raise ScheduleError(f"{path}: cannot read the clip number {r['clip']!r}")
                out.setdefault((ep, int(num.group(1))), {})[variant] = (
                    ClipFile(r["file"], float(r["duration"]), float(r["size_MB"]) * MIB), excerpt)
    return out


def build_clips(inventory: dict[tuple[int, int], ClipFile],
                variants: dict[tuple[int, int], dict[str, tuple[ClipFile, str]]]) -> list[Clip]:
    """Join the inventory and the variants. A variant of a clip the inventory lacks is refused: it is a mismatch the
    owner must look at, not something to skip."""
    stray = sorted(set(variants) - set(inventory))
    if stray:
        raise ScheduleError("short manifests list clips that are not in the inventory: "
                            + ", ".join(f"E{e} c{n}" for e, n in stray))
    clips = []
    for (ep, n), v in sorted(inventory.items()):
        got = variants.get((ep, n), {})
        clips.append(Clip(ep, n, v, got["90s"][0] if "90s" in got else None,
                          got["140s"][0] if "140s" in got else None,
                          next((x[1] for x in got.values() if x[1]), "")))
    return clips


# ---- file choice and eligibility ----------------------------------------------

def choose_file(platform: str, clip: Clip) -> tuple[Optional[ClipFile], str]:
    """(file, rule applied). file is None when nothing fits; the rule text then says why."""
    full = clip.v
    if platform == "x":
        for variant, f in (("_140s", clip.v140), ("_90s", clip.v90)):
            if f is not None and f.seconds <= 140:
                return f, f"X uses the {variant} cut when it exists"
        if full.seconds <= 140:
            return full, "X uses the full clip when it is 140 s or less (no shorter cut exists)"
        return None, f"INELIGIBLE. {round(full.seconds)} s is over X's 140 s and there is no _140s or _90s cut"
    if platform == "facebook":
        if clip.v90 is not None and clip.v90.seconds <= 90:
            return clip.v90, "Facebook uses the _90s cut when it exists"
        if full.seconds <= 90:
            return full, "Facebook uses the full clip when it is 90 s or less (no _90s cut exists)"
        return None, f"INELIGIBLE. {round(full.seconds)} s is over Facebook's 90 s and there is no _90s cut"
    if platform == "instagram" and (full.mb > MAX_MB["instagram"] or full.seconds > MAX_SECONDS["instagram"]):
        over = (f"{round(full.mb)} MB, over the 300 MB Instagram limit" if full.mb > MAX_MB["instagram"]
                else f"{round(full.seconds)} s, over the 900 s Instagram limit")
        v90 = clip.v90
        if v90 is not None and v90.mb <= MAX_MB["instagram"] and v90.seconds <= MAX_SECONDS["instagram"]:
            return v90, f"Instagram uses the _90s cut {v90.name} because the full clip {full.name} is {over}"
        return None, (f"INELIGIBLE. {full.name} is {over}, and there is no _90s cut that fits "
                      "(needs a smaller re-encode)")
    return full, f"{LABEL[platform]} uses the full V clip"


# ---- copy and evidence --------------------------------------------------------

@dataclass
class Copy:
    guest: str = ""
    title: str = ""
    description: str = ""
    full_url: str = ""
    long_text: str = ""
    x_text: str = ""
    source: str = "no VA sheet row, metadata or Asana text on record"
    va: dict[str, str] = field(default_factory=dict)   # url columns of the VA row, for evidence


def parse_va(values_by_tab: dict[str, list[list[str]]]) -> dict[tuple[int, int], Copy]:
    """(episode, clip) -> Copy from the three VA tabs. The 2024 tab leaves description/guest empty; they are read out of
    the post text ("In this short clip, <guest>, <title>, joins ... to discuss <description>.")."""
    out: dict[tuple[int, int], Copy] = {}
    for tab, vals in values_by_tab.items():
        for i, raw in enumerate(vals[1:], start=2):
            r = list(raw) + [""] * (15 - len(raw))
            if not (r[0].strip().isdigit() and r[1].strip().isdigit()):
                continue
            key = (int(r[0]), int(r[1]))
            text = r[8].strip()
            if text.endswith('"') and text.count('"') % 2 == 1:
                text = text[:-1].rstrip()      # the VA sheet's 2024-25 rows end with a stray quote
            desc, guest, title = r[7].strip(), r[4].strip(), r[5].strip()
            first = text.split("\n\n", 1)[0]
            if not desc:
                m = re.search(r"to discuss (.+)$", first, re.S)
                desc = re.sub(r"\s+#\w.*$", "", m.group(1)).strip().rstrip(".") if m else ""
            if not guest:
                m = re.match(r"In this short clip(?: from Episode \d+)?,? (.+?), joins ", first)
                if m:
                    guest, _, title = m.group(1).partition(", ")
            url = re.search(r"View the full episode here:\s*(https://\S+)", text)
            if key in out:
                raise ScheduleError(f"VA sheet lists E{key[0]} clip {key[1]} twice (tab {tab} row {i})")
            out[key] = Copy(guest=guest, title=title, description=desc, full_url=url.group(1) if url else r[3].strip(),
                            long_text=text, x_text=r[9].strip(), source=f"VA sheet {tab} tab row {i}",
                            va={"yt_clip": r[6].strip(), "li": r[11].strip(), "yt": r[12].strip(),
                                "other": " ".join(r[10:15])})
    return out


def core(text: str) -> str:
    """The part of a post text that is about THIS clip: after "to discuss" and before the shared footer."""
    text = (text or "").split("\n\nView the full episode", 1)[0]
    return text.split(" to discuss ", 1)[-1]


def toks(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", core(text).lower().replace("@", "")))


def buffer_match(texts: Sequence[str], posts: Sequence[dict], platform: str) -> Optional[dict]:
    """A sent or scheduled Buffer post on this platform whose text contains >= 85% of the words of one of `texts`."""
    for t in texts:
        want = toks(t)
        if len(want) < 6:
            continue
        for p in posts:
            if p.get("_channelKey") not in (None, platform):    # tagged by tag_posts: another channel of the service
                continue
            if p.get("channelService") != BUFFER_SERVICE[platform] or p.get("status") not in ("sent", "scheduled", "sending"):
                continue
            if len(want & toks(p.get("text", ""))) / len(want) >= 0.85:
                return p
    return None


NOT_A_TARGET = "_not_a_target"


def tag_posts(posts: Sequence[dict], channels: Sequence[Any]) -> None:
    """Name the channel each post went to (`_channelKey`), so a post on the personal LinkedIn profile is not taken
    for a post on the company page. A post on another channel of the account is marked NOT_A_TARGET; one on a channel the account does not list stays untagged (matched by service)."""
    from scripts.podcast_lib.buffer_client import CHANNEL_SPECS
    keys: dict[str, str] = {}
    failed: set[str] = set()      # services where a spec could not be evaluated: target and non-target cannot be told apart
    for spec in CHANNEL_SPECS:
        for c in channels:
            try:
                if c.service == spec.service and (spec.type_ is None or c.type == spec.type_) and spec.matches(c):
                    keys[c.id] = spec.key
            except Exception:    # a spec that cannot be evaluated here (for example a missing env name) tags nothing
                failed.add(spec.service)
    covered = {spec.service for spec in CHANNEL_SPECS} - failed       # services we can tell targets apart in
    known = {c.id for c in channels if c.service in covered}
    for p in posts:
        cid = p.get("channelId")
        if cid in keys:
            p["_channelKey"] = keys[cid]
        elif cid in known:
            p["_channelKey"] = NOT_A_TARGET     # a channel of this account that is not a target: never a match


@dataclass(frozen=True)
class Evidence:
    state: str     # posted | verify | none
    note: str


def detect(clip: Clip, copy: Copy, posts_a: Sequence[dict], posts_b: Sequence[dict],
           old_texts: dict[str, list[str]]) -> dict[str, Evidence]:
    """Per platform: is this clip already there? `old_texts` are texts a platform chunk of the existing task carried."""
    out: dict[str, Evidence] = {}
    base = [t for t in (copy.description, copy.long_text) if t]   # long_text counts by its clip-specific core

    def hit(platform: str) -> Optional[dict]:
        posts = posts_a if BUFFER_ACCOUNT[platform] == "A" else posts_b
        return buffer_match(base + old_texts.get(platform, []), posts, platform)

    for platform in PLATFORMS:
        p = hit(platform)
        if p is not None:
            out[platform] = Evidence("posted", f"Buffer shows a {p['status']} post {p['id']} on {LABEL[platform]} "
                                               f"({(p.get('sentAt') or p.get('dueAt') or '')[:10]})")
    va = copy.va
    if "youtube" not in out:
        if va.get("yt_clip") or "youtu" in va.get("yt", ""):
            out["youtube"] = Evidence("posted", "VA sheet records a YouTube link: " + (va.get("yt_clip") or va["yt"]).split()[0])
        else:
            out["youtube"] = Evidence("verify", "no YouTube clip link in the VA sheet and no matching post in Buffer; "
                                                "the VA uploaded clips natively, so absence is not proof")
    if "linkedin_page" not in out:
        if LINKEDIN_POST_RE.search(va.get("li", "")):
            out["linkedin_page"] = Evidence("posted", "VA sheet records a LinkedIn post: " + va["li"].split()[0])
        else:
            why = ("the VA sheet's LinkedIn cell is only an admin-feed link" if va.get("li")
                   else "no LinkedIn post URL in the VA sheet and no matching post in Buffer")
            out["linkedin_page"] = Evidence("verify", why + "; absence is not proof")
    if "x" not in out:
        m = STATUS_URL_RE.search(va.get("other", ""))
        if m:
            out["x"] = Evidence("posted", "VA sheet records an X post: https://" + m.group(0))
        elif copy.x_text:
            out["x"] = Evidence("verify", "the VA drafted X text but recorded no X URL")
        else:
            out["x"] = Evidence("none", "no X post found in Buffer or the VA sheet")
    for platform in ("instagram", "facebook"):
        out.setdefault(platform, Evidence("none", f"no {LABEL[platform]} post found in Buffer"))
    return out


# ---- the dates ------------------------------------------------------------------

def us_federal_holidays(year: int) -> set[date]:
    """The 11 US federal holidays, with the Friday/Monday observance when one falls on a weekend."""
    def nth(month: int, weekday: int, k: int) -> date:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7 + 7 * (k - 1))
        return d

    last_may = date(year, 5, 31)
    while last_may.weekday() != 0:
        last_may -= timedelta(days=1)
    fixed = [date(year, 1, 1), date(year, 6, 19), date(year, 7, 4), date(year, 11, 11), date(year, 12, 25)]
    observed = set()
    for d in fixed:
        observed.add(d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d)
    observed |= {nth(1, 0, 3), nth(2, 0, 3), last_may, nth(9, 0, 1), nth(10, 0, 2), nth(11, 3, 4)}
    return observed


def weekday_slots(count: int, start: date, taken: set[date]) -> list[date]:
    """`count` consecutive business days from `start`: Mon-Fri, no US federal holiday, not in `taken`."""
    out: list[date] = []
    day = start
    while len(out) < count:
        if (day.weekday() < 5 and day not in taken
                and day not in us_federal_holidays(day.year) | us_federal_holidays(day.year + 1)):
            out.append(day)
        day += timedelta(days=1)
    return out


# ---- posting info ---------------------------------------------------------------

@dataclass
class PlatformPlan:
    platform: str
    state: str                       # todo | verify | posted | ineligible
    file: Optional[ClipFile]
    rule: str
    note: str                        # evidence or the reason


def plan_platforms(clip: Clip, evidence: dict[str, Evidence], platforms: Sequence[str]) -> list[PlatformPlan]:
    out = []
    for p in platforms:
        f, rule = choose_file(p, clip)
        ev = evidence[p]
        if ev.state == "posted":
            out.append(PlatformPlan(p, "posted", f, rule, ev.note))
        elif f is None:
            out.append(PlatformPlan(p, "ineligible", None, rule, rule))
        else:
            out.append(PlatformPlan(p, "verify" if ev.state == "verify" else "todo", f, rule, ev.note))
    return out


def trailing_text(notes: str) -> str:
    """Whatever the owner wrote after the generated POSTING INFO block."""
    if POSTING_END not in notes:
        return ""
    return notes.split(POSTING_END, 1)[1].strip("\n")


def split_chunks(notes: str) -> tuple[str, dict[str, str]]:
    """(text before the POSTING INFO block, {platform: raw chunk}) from existing task notes."""
    if POSTING_START not in notes:
        return notes.rstrip() + "\n", {}
    head, _, rest = notes.partition(POSTING_START)
    inner = rest.split(POSTING_END, 1)[0]
    chunks: dict[str, str] = {}
    for chunk in re.split(r"^(?=--- )", inner, flags=re.M):
        platform = next((p for h, p in SECTION_HEADS if chunk.startswith("--- " + h)), None)
        if platform:
            chunks[platform] = re.split(r"^Note: ", chunk, maxsplit=1, flags=re.M)[0].rstrip() + "\n"
    return head.rstrip() + "\n", chunks


def chunk_texts(chunk: str) -> list[str]:
    return [m.strip() for m in re.findall(r"^<<<\n(.*?)\n>>>", chunk, re.S | re.M)]


def carried_media_lines(chunk: str, file_name: str) -> list[str]:
    """The indented Video lines an old chunk had under the same file name."""
    lines, take = [], False
    for ln in chunk.splitlines():
        if ln.startswith("File: "):
            take = ln.startswith(f"File: {file_name} ")
            continue
        if take and ln.startswith("  Video"):
            lines.append(ln)
        elif take and not ln.startswith("  "):
            take = False
    return lines


def render_chunk(pp: PlatformPlan, clip: Clip, copy: Copy, due: datetime, old: Optional[str]) -> str:
    p = pp.platform
    lines = [f"--- {HEAD[p]} ---", f"Account: {ACCOUNT[p]}"]
    lines.append(youtube_title(clip, copy) if p == "youtube"
                 else "Title: none (LinkedIn video post)" if p == "linkedin_page" else "Title: none")
    f = pp.file
    if f is not None:
        lines.append(f"File: {f.name} (vertical, {f.resolution}, {round(f.seconds)} s, {round(f.mb)} MB)")
        lines += (carried_media_lines(old, f.name) if old else []) or [f"  Video (public https): {MEDIA_PENDING}"]
        if p == "youtube":
            lines.append("  Post as: " + ("Short" if f.seconds <= 180 else "regular video"))
    if pp.state == "ineligible":
        lines.append(f"Status: {pp.rule}")
        return "\n".join(lines) + "\n"
    lines.append(f"File choice: {pp.rule}")
    if pp.state == "verify":
        lines.append(f"Status: not posted (check Studio first: {pp.note}).")
    else:
        lines.append(f"Status: not posted. {pp.note[:1].upper()}{pp.note[1:]}.")
    if pp.state in ("todo", "verify"):
        lines.append(f"Proposed time: {due.astimezone(SHOW_ZONE):%Y-%m-%d %H:%M} ET "
                     "(task due date; 07:00 is a default, not confirmed).")
        kept = old_text(old)
        fresh = copy.x_text if p == "x" else copy.long_text
        text = kept or fresh
        label = ("Text (VA sheet column J)" if p == "x" else "Text (VA sheet column I, verbatim)") if " ".join(text.split()) == " ".join(fresh.split()) \
            else "Text (kept from the existing task notes)"
        if text:
            lines += ["", label + ":", "<<<", text, ">>>"]
        else:
            lines.append("Text: NONE ON RECORD. Write and approve the copy before this task is approved.")
    return "\n".join(lines) + "\n"


def youtube_title(clip: Clip, copy: Copy) -> str:
    """"Title: Episode 42 | Clip 11 | Guest | Role"; YouTube allows 100 characters, so a long role is left off."""
    parts = [f"Episode {clip.ep}", f"Clip {clip.n}", copy.guest, copy.title]
    full = " | ".join(x for x in parts if x)
    return "Title: " + (full if len(full) <= 100 else " | ".join(x for x in parts[:3] if x))


def old_text(chunk: Optional[str]) -> str:
    texts = chunk_texts(chunk or "")
    return texts[0] if texts else ""


def render_posting_info(clip: Clip, copy: Copy, plans: Sequence[PlatformPlan], old: dict[str, str],
                        due: datetime, today: date) -> str:
    live = [pp for pp in plans if pp.state in ("todo", "verify")]
    lines = [f"{POSTING_START} (updated {today.isoformat()}, {GENERATED_MARK}",
             "Where to post: " + (", ".join(LABEL[pp.platform] for pp in live) or "nowhere: nothing left to post")
             + ". TikTok is not connected."]
    for pp in plans:
        if pp.state == "posted":
            lines.append(f"Already posted, no subtask: {LABEL[pp.platform]} ({pp.note}).")
        elif pp.state == "ineligible":
            lines.append(f"Cannot post, no subtask: {LABEL[pp.platform]} ({pp.note}).")
    kept = [LABEL[p] for p in ("youtube", "linkedin_page") if not any(pp.platform == p for pp in plans)]
    if kept:
        lines.append(f"{' and '.join(kept)}: their subtasks and sections (if any) are the existing ones, {KEPT_MARK}")
    lines.append("Never put API key values in Asana; the env var names below say which key to use.")
    lines.append("")
    by = {pp.platform: pp for pp in plans}
    for p in PLATFORMS:
        if p in by:
            if by[p].state != "posted":
                lines += [render_chunk(by[p], clip, copy, due, old.get(p)).rstrip(), ""]
        elif p in old:
            lines += [old[p].rstrip(), ""]      # an existing task's YouTube / LinkedIn chunk, kept as written
    lines.append(POSTING_END)
    return "\n".join(lines)


# ---- the plan ---------------------------------------------------------------------

@dataclass
class ClipPlan:
    clip: Clip
    key: str
    copy: Copy
    platforms: list[PlatformPlan]
    existing: Optional[at.RemoteTask]
    kept_date: bool
    due: Optional[datetime] = None
    frozen: bool = False         # approved or scheduled: this tool never moves it
    slot: bool = True           # False: nothing left to post, so it takes no weekday

    @property
    def live(self) -> list[PlatformPlan]:
        return [p for p in self.platforms if p.state in ("todo", "verify")]


def parse_episodes(spec: str) -> set[int]:
    try:
        return {int(x) for x in spec.split(",") if x.strip()}
    except ValueError:
        raise ScheduleError(f"--last-episodes {spec!r} must look like 33,34") from None


def parse_reslot(specs: Sequence[str]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for spec in specs:
        m = re.fullmatch(r"(\d+):(\d+)", spec)
        if not m:
            raise ScheduleError(f"--reslot {spec!r} must look like 30:3")
        out.add((int(m.group(1)), int(m.group(2))))
    return out


def parse_keep(specs: Sequence[str]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for spec in specs:
        m = re.fullmatch(r"(\d+):(\d+)-(\d+)", spec)
        if not m or int(m.group(3)) < int(m.group(2)):
            raise ScheduleError(f"--keep-dates {spec!r} must look like 42:11-20")
        out |= {(int(m.group(1)), n) for n in range(int(m.group(2)), int(m.group(3)) + 1)}
    return out


def remote_head_facts(task: at.RemoteTask) -> Copy:
    """Guest, title, description and the full-episode URL from the head of an existing clip task."""
    head, _ = split_chunks(task.notes)
    c = Copy(source="existing Asana task notes")
    m = re.search(r"^Episode \d+ clip \d+: ([^,\n]+)(?:, (.+))?$", head, re.M)
    if m:
        c.guest, c.title = m.group(1).strip(), (m.group(2) or "").strip()
    m = re.search(r"^Clip description: (.+)$", head, re.M)
    c.description = m.group(1).strip() if m else ""
    m = re.search(r"^Full episode: (\S+)", head, re.M)
    c.full_url = m.group(1) if m else ""
    return c


def build_plans(clips: Sequence[Clip], copies: dict[tuple[int, int], Copy], remote: at.Remote,
                posts_a: Sequence[dict], posts_b: Sequence[dict], keep: set[tuple[int, int]],
                episode_facts: Callable[[int], Copy], gid_to_section: dict[str, str]) -> list[ClipPlan]:
    plans = []
    for clip in clips:
        key = at.clip_parent_key(clip.ep, clip.n)
        existing = remote.by_key.get(key)
        copy = copies.get((clip.ep, clip.n)) or Copy()
        facts = remote_head_facts(existing) if existing else Copy()
        merged = Copy(guest=facts.guest or copy.guest, title=facts.title or copy.title,
                      description=facts.description or copy.description, full_url=facts.full_url or copy.full_url,
                      long_text=copy.long_text, x_text=copy.x_text, va=copy.va,
                      source=copy.source if (copy.long_text or copy.description) else
                      facts.source if existing else copy.source)
        ef = episode_facts(clip.ep)
        for attr in ("guest", "title", "full_url"):
            if not getattr(merged, attr):
                setattr(merged, attr, getattr(ef, attr))
        _, old = split_chunks(existing.notes) if existing else ("", {})
        evidence = detect(clip, merged, posts_a, posts_b, {p: chunk_texts(c) for p, c in old.items()})
        # a task that already has its own YouTube / LinkedIn chunks or subtasks keeps them; only X, Instagram and
        # Facebook are managed for it
        owns_yt_li = existing is not None and (
            KEPT_MARK in existing.notes if GENERATED_MARK in existing.notes else
            any(p in old for p in ("youtube", "linkedin_page"))
            or any(f"{key}/{SLUG[p]}" in remote.by_key for p in ("youtube", "linkedin_page")))
        managed = ["x", "instagram", "facebook"] if owns_yt_li else list(PLATFORMS)
        frozen = existing is not None and at.frozen_reason(existing, gid_to_section) is not None
        plans.append(ClipPlan(clip, key, merged, plan_platforms(clip, evidence, managed), existing,
                              (clip.ep, clip.n) in keep or frozen, frozen=frozen))
    # a clip with no guest on record (E37 clip 4 has no sheet row) takes it from another clip of its episode
    known = {}
    for p in plans:
        if p.copy.guest:
            known.setdefault(p.clip.ep, (p.copy.guest, p.copy.title))
    for p in plans:
        if not p.copy.guest and p.clip.ep in known:
            p.copy.guest, p.copy.title = known[p.clip.ep]
    return plans


def assign_dates(plans: list[ClipPlan], start: date, hhmm: str,
                 reslot: frozenset[tuple[int, int]] = frozenset()) -> list[str]:
    """Oldest first, one per business day. Kept-date clips keep their existing due date and occupy that day.
    A reslot clip leaves the sequence: it keeps its own day when that day is a free business day, else takes the next
    free weekday after it (so a rerun does not move it again), before the sequence is laid out; the others flow around it. Returns problems (a kept-date clip with no due date)."""
    problems = []
    taken: set[date] = set()
    unknown = reslot - {(p.clip.ep, p.clip.n) for p in plans}
    if unknown:
        problems.append("--reslot names clips that are not scheduled: " + ", ".join(f"{e}:{n}" for e, n in sorted(unknown)))
    for p in plans:
        if p.kept_date and (p.clip.ep, p.clip.n) not in reslot:
            if p.existing is None or p.existing.due is None:
                problems.append(f"{p.key} is kept-date but has no existing task or due date")
                continue
            p.due = p.existing.due
            taken.add(p.existing.due.astimezone(SHOW_ZONE).date())
    moved = [p for p in plans if (p.clip.ep, p.clip.n) in reslot]
    for p in moved:
        if p.existing is None or p.existing.due is None:
            problems.append(f"{p.key} is --reslot but has no existing task or due date")
            continue
        if p.frozen:
            problems.append(f"{p.key} is --reslot but is approved or scheduled; this tool never moves it")
            continue
        p.kept_date = False
        cur = p.existing.due.astimezone(SHOW_ZONE).date()
        # a clip moves only when its own day is held by another kept clip (or is not a business day); a clip already
        # on a free day stays, so a rerun does not move it again
        if cur >= start and weekday_slots(1, cur, taken)[0] == cur:
            day = cur
        else:
            day = weekday_slots(1, max(cur + timedelta(days=1), start), taken)[0]
        taken.add(day)
        p.due = at.due_at(day, hhmm)
        p.slot = True
    todo = [p for p in plans if not p.kept_date and (p.clip.ep, p.clip.n) not in reslot]
    for p in todo:
        p.slot = bool(p.live)        # a clip with nothing left to post takes no weekday
    slotted = [p for p in todo if p.slot]
    for p, day in zip(slotted, weekday_slots(len(slotted), start, taken)):
        p.due = at.due_at(day, hhmm)
    return problems


def _undated(notes: str) -> str:
    return re.sub(r"\(updated \d{4}-\d{2}-\d{2}", "(updated", notes)


def desired_tasks(plans: Sequence[ClipPlan], remote: at.Remote, hhmm: str, today: date) -> list[at.Task]:
    tasks = []
    for p in plans:
        key, clip, copy = p.key, p.clip, p.copy
        due = p.due
        old_head, old = split_chunks(p.existing.notes) if p.existing else ("", {})
        label = f"{due.isoformat()} ({at.ZONE_LABEL}" + (", default time, adjust before approving)" if hhmm == at.DEFAULT_TIME else ")") if due else ""
        if p.existing:
            head = old_head if p.kept_date or due is None else (
                RULE_RE.sub(f"Scheduled weekday rule: {label}", old_head, count=1) if RULE_RE.search(old_head)
                else old_head + f"Scheduled weekday rule: {label}\n")
        else:
            head = "\n".join(filter(None, [
                at._marker(key), f"Episode {clip.ep} clip {clip.n}: {copy.guest or '(guest not on record)'}"
                + (f", {copy.title}" if copy.title else ""),
                f"Clip description: {copy.description or '(none on record: write it before approving)'}",
                f"Full episode: {copy.full_url or '(not recorded)'}",
                f"Scheduled weekday rule: {label}" if due else "Scheduled weekday rule: (no date: nothing left to post)",
                f"Copy source: {copy.source}",
                f"Clip excerpt (short/manifest.csv): {clip.excerpt}" if clip.excerpt else "",
            ])) + "\n"
        info = render_posting_info(clip, copy, p.platforms, old, due or at.due_at(today, hhmm), today)
        notes = head.rstrip() + "\n\n" + info
        tail = trailing_text(p.existing.notes) if p.existing else ""
        if tail.strip():
            notes += "\n\n" + tail.strip() + "\n"
        if p.existing and _undated(p.existing.notes) == _undated(notes):
            notes = p.existing.notes      # the same content on a later day is not a change (the header says when it was written)
        children: list[at.Task] = []
        if due is not None:
            for slug, name in V_SUBTASK_NAMES.items():
                ckey = f"{key}/{slug}"
                ce = remote.by_key.get(ckey)
                platform = next((q for q, s in SLUG.items() if s == slug), None)
                pp = next((x for x in p.platforms if x.platform == platform), None)
                wanted = slug in ("drive", "verify") or (pp is not None and pp.state in ("todo", "verify"))
                if slug in ("yt-h", "yt-verify"):   # whenever the clip has a YouTube subtask (made now, or already there)
                    wanted = (f"{key}/yt-v" in {c.key for c in children}
                              or any(f"{key}/{y}" in remote.by_key for y in at.YT_SLUGS))
                if ce is not None:
                    children.append(at.Task(ckey, ce.name, _sub_notes_keep(ce), due if not p.kept_date else ce.due,
                                            spec=at.CLIP_BY_SLUG.get(slug)))
                elif wanted:
                    children.append(at.Task(ckey, name.format(ep=clip.ep, n=clip.n), _sub_notes(ckey, pp, p),
                                            due, spec=at.CLIP_BY_SLUG.get(slug)))
            # existing subtasks the V-only template does not know (yt-h, li-me-*, ...) stay as they are
            known = {c.key for c in children}
            for k, rt in remote.by_key.items():
                if rt.parent_gid and p.existing and rt.parent_gid == p.existing.gid and k not in known:
                    children.append(at.Task(k, rt.name, _sub_notes_keep(rt), rt.due, spec=at.spec_for_key(k)))
        tasks.append(at.Task(key=key, name=f"Post Episode {clip.ep} clip {clip.n}", notes=notes, due=due,
                             section=NEW_SECTION, children=tuple(children)))
    return tasks


def _sub_notes_keep(rt: at.RemoteTask) -> str:
    return rt.notes


def _sub_notes(ckey: str, pp: Optional[PlatformPlan], plan: ClipPlan) -> str:
    lines = [at._marker(ckey)]
    if pp is not None:
        lines.append(f"Platform: {LABEL[pp.platform]}. File: {pp.file.name if pp.file else '(none)'} ({pp.rule}).")
        if pp.state == "verify":
            lines.append(f"{VERIFY_FLAG}: {pp.note}.")
        lines.append("Text, account and status are in the parent task notes (POSTING INFO). Not approved: nothing "
                     "posts until the owner moves the parent to Scheduled.")
    elif ckey.endswith("/yt-h"):
        lines.append("The horizontal video: scheduled by `youtube_studio upload-clip --orientation H`, which records its "
                     "URL and `Scheduled:` time here. Left open until verify-public finds it public.")
    elif ckey.endswith("/yt-verify"):
        lines.append("Completed only by `youtube_studio verify-public` once the scheduled YouTube video is publicly "
                     "watchable (an unauthenticated check). Never complete it by hand before that.")
    elif ckey.endswith("/drive"):
        files = sorted({f.name for q in plan.live if (f := q.file)} | {plan.clip.v.name})
        lines.append("Files to put on the public media host (and world-readable in Drive): " + ", ".join(files))
    else:
        lines.append("Complete only when every post subtask above is done and its URL recorded (asana_tracking verify).")
    return "\n".join(lines)


# ---- sources (network) --------------------------------------------------------------

def all_posts(call: Callable[[dict[str, Any]], Any], org: str, max_pages: int = 30) -> list[dict]:
    """Every post of one Buffer organization, 100 a page. A history longer than `max_pages` pages is refused: older
    posts left out would be taken for "not posted" and scheduled again."""
    posts: list[dict] = []
    after = None
    for _ in range(max_pages):
        args: dict[str, Any] = {"organizationId": org, "first": 100}
        if after:
            args["after"] = after
        r = call(args)
        page = r[0] if isinstance(r, list) else r
        posts += [e["node"] for e in page["edges"]]
        if not page["pageInfo"]["hasNextPage"]:
            return posts
        after = page["pageInfo"]["endCursor"]
    raise ScheduleError(f"the Buffer history has more than {max_pages} pages of posts; raise the limit rather than "
                        "schedule from a partial history")


def fetch_buffer_posts(env: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Every post of Buffer accounts A and B, read-only (list_posts only). BufferClient unwraps the live
    server's [page, rateLimit] reply; all_posts still tolerates a wrapped page."""
    from scripts.podcast_lib.buffer_client import BufferClient
    result = []
    for acct in ("A", "B"):
        env_name = BUFFER_KEYS[acct]
        if not env.get(env_name):
            raise ScheduleError(f"{env_name} is not set in scripts/podcast_lib/.env")
        with BufferClient(env[env_name]) as bc:
            from scripts.podcast_lib.buffer_client import resolve_org
            org, _ = resolve_org(bc)           # the one organization of this account: no id is kept in the repo
            posts = all_posts(lambda args: bc.call("list_posts", args), org)
            tag_posts(posts, bc.list_channels(org))
        result.append(posts)
    return result[0], result[1]


def fetch_va_tabs() -> dict[str, list[list[str]]]:
    from scripts.podcast_lib.clips_sheet import _gws_json
    out = {}
    for tab in ("2024", "2025", "2026"):
        data = _gws_json(["sheets", "spreadsheets", "values", "get", "--params", json.dumps({
            "spreadsheetId": at.VA_SHEET_ID, "range": f"'{tab}'!A1:O300"})])
        out[tab] = data.get("values", [])
    return out


def episode_facts_from_repo(repo: Path, va_tabs: dict[str, list[list[str]]]) -> Callable[[int], Copy]:
    """Guest, title and full-episode URL for an episode that has no clip text on record: the VA's Full Episode row,
    then the Hugo episode page and episode metadata."""
    full_rows: dict[int, Copy] = {}
    for vals in va_tabs.values():
        for raw in vals[1:]:
            r = list(raw) + [""] * 15
            if r[0].strip().isdigit() and r[1].strip().lower().startswith("full") and r[4].strip():
                full_rows.setdefault(int(r[0]), Copy(guest=r[4].strip(), title=r[5].strip(), full_url=r[3].strip()))

    def facts(ep: int) -> Copy:
        c = full_rows.get(ep, Copy())
        page = repo / "hugosite" / "content" / "episode" / f"episode{ep}.md"
        m = re.search(r'^youtube = "([^"]+)"', page.read_text(), re.M) if page.is_file() else None
        full_url = f"https://youtu.be/{m.group(1)}" if m else c.full_url
        guest, title = c.guest, c.title
        meta = repo / "episodes" / f"Episode{ep}" / f"SIB_E{ep}_metadata.yaml"
        if (not guest) and meta.is_file():
            from scripts.podcast_lib.clip_yaml import load_metadata
            g = (load_metadata(meta).get("episode") or {}).get("guest") or {}
            guest = (g.get("full_name") or "").strip()
            title = (g.get("full_title") or g.get("company") or "").strip()
        return Copy(guest=guest, title=title, full_url=full_url)
    return facts


def episode_metadata_copy(repo: Path, clips: Sequence[Clip]) -> dict[tuple[int, int], Copy]:
    """Clip descriptions that live in an episode's metadata (Episode45 has them), rendered with its clip_long template."""
    from scripts.podcast_lib.clip_yaml import load_metadata
    out: dict[tuple[int, int], Copy] = {}
    for ep in sorted({c.ep for c in clips}):
        meta = repo / "episodes" / f"Episode{ep}" / f"SIB_E{ep}_metadata.yaml"
        if not meta.is_file():
            continue
        data = load_metadata(meta)
        episode = data.get("episode") or {}
        guest = episode.get("guest") or {}
        tmpl = (data.get("templates") or {})
        for c in data.get("clips") or []:
            desc = (c.get("description") or "").strip().rstrip(".")
            if not desc:
                continue
            out[(ep, int(c["number"]))] = Copy(
                guest=(guest.get("full_name") or ""), title=(guest.get("full_title") or ""), description=desc,
                source=f"episodes/Episode{ep}/SIB_E{ep}_metadata.yaml clip {c['number']}"
                       + (" (post text rendered from its clip_long template)" if tmpl.get("clip_long") else ""))
    return out


# ---- run ---------------------------------------------------------------------------

class PacedClient(AsanaClient):
    """Asana's free plan allows about 150 requests a minute and a 429 on a write is never retried, so writes are
    spaced out. Reads are unaffected."""
    interval = 0.55

    def _request(self, method: str, path: str, **kw: Any) -> Any:
        if method in ("POST", "PUT"):
            _time.sleep(self.interval)
        return super()._request(method, path, **kw)


@dataclass
class Sources:
    clips: list[Clip]
    copies: dict[tuple[int, int], Copy]
    posts_a: list[dict]
    posts_b: list[dict]
    episode_facts: Callable[[int], Copy]


def clash_lines(plans: Sequence[ClipPlan]) -> list[str]:
    """Days that more than one clip holds. A kept or approved date is never moved, so this only reports it
    (--reslot moves a non-approved clip off the day)."""
    by_day: dict[date, list[ClipPlan]] = {}
    for p in plans:
        if p.due is not None:
            by_day.setdefault(p.due.astimezone(SHOW_ZONE).date(), []).append(p)
    # a day shared only by approved clips is not reported: they are never moved and --reslot refuses them
    return [f"CLASH {d}: {', '.join(p.key for p in group)} share one day" for d, group in sorted(by_day.items())
            if len(group) > 1 and not all(p.frozen for p in group)]


def render_report(out: TextIO, plans: Sequence[ClipPlan], actions: Sequence[at.Action], counts_label: str,
                  problems: Sequence[str]) -> None:
    dated = [p for p in plans if p.due is not None]
    print(f"Clips: {len(plans)}; with a date: {len(dated)}; kept dates: {sum(p.kept_date for p in plans)}", file=out)
    days = sorted(p.due.astimezone(SHOW_ZONE).date() for p in dated if not p.kept_date)
    if days:
        print(f"New weekday sequence: {days[0]} .. {days[-1]} ({len(days)} days)", file=out)
    byep: dict[int, list[int]] = {}
    for p in plans:
        byep.setdefault(p.clip.ep, []).append(p.clip.n)
    print("Tasks per episode: " + ", ".join(f"E{e}={len(v)}" for e, v in sorted(byep.items())), file=out)
    tally: dict[str, int] = {}
    for p in plans:
        for pp in p.platforms:
            tally[f"{LABEL[pp.platform]} {pp.state}"] = tally.get(f"{LABEL[pp.platform]} {pp.state}", 0) + 1
    for k in sorted(tally):
        print(f"  {k}: {tally[k]}", file=out)
    for kind in ("parent", "subtask"):
        ops = [a for a in actions if a.kind == kind]
        print(f"{kind}s: create {sum(a.op == 'create' for a in ops)}, update {sum(a.op == 'update' for a in ops)}, "
              f"unchanged {sum(a.op == 'noop' and not a.reason for a in ops)}, "
              f"frozen (not touched) {sum(bool(a.reason) for a in ops)}", file=out)
    for a in actions:
        if a.kind == "parent" and a.reason:
            print(f"FROZEN {a.task.key}: {a.reason}", file=out)
    for msg in problems:
        print(f"PROBLEM: {msg}", file=out)
    print(counts_label, file=out)


def run(args: Any, client: AsanaClient, out: TextIO, *, sources: Optional[Sources] = None,
        today: Optional[date] = None, apply: bool = False) -> int:
    today = today or datetime.now(SHOW_ZONE).date()
    if args.start < today:
        raise ScheduleError(f"--start {args.start} is in the past (today {today})")
    hhmm = args.time or at.DEFAULT_TIME
    if sources is None:
        from scripts.podcast_lib.secrets_env import read_env_file
        repo = at.REPO_ROOT
        inv = read_inventory(Path(args.inventory).expanduser())
        variants = read_variants(Path(args.shorts_root).expanduser(), sorted({e for e, _ in inv}))
        clips = build_clips(inv, variants)
        va_tabs = fetch_va_tabs()
        copies = episode_metadata_copy(repo, clips)
        copies.update(parse_va(va_tabs))
        posts_a, posts_b = fetch_buffer_posts(read_env_file(ENV_PATH))
        sources = Sources(clips, copies, posts_a, posts_b, episode_facts_from_repo(repo, va_tabs))
    remote = at.load_remote(client)
    gid_to_section = {g: n for n, g in remote.sections.items()}
    keep = parse_keep(args.keep_dates)
    last = parse_episodes(getattr(args, "last_episodes", "") or "")
    have = {c.ep for c in sources.clips}
    unknown = sorted(({e for e, _ in keep} | last) - have)
    if unknown:
        raise ScheduleError("--keep-dates/--last-episodes name episodes with no clips: " + ", ".join(map(str, unknown)))
    try:
        clip_quote_gate.require([(c.ep, c.n) for c in sources.clips], at.REPO_ROOT,
                                allow=getattr(args, "allow_missing_quote", False))
    except clip_quote_gate.QuoteGateError as e:
        raise ScheduleError(str(e)) from None
    clips_in_order = sorted(sources.clips, key=lambda c: (c.ep in last, c.ep, c.n))   # sorted() is stable
    plans = build_plans(clips_in_order, sources.copies, remote, sources.posts_a, sources.posts_b, keep,
                        sources.episode_facts, gid_to_section)
    problems = assign_dates(plans, args.start, hhmm, frozenset(parse_reslot(getattr(args, "reslot", []) or [])))
    _, actions = at.plan_actions(desired_tasks(plans, remote, hhmm, today), remote)
    if NEW_SECTION not in remote.sections:
        raise ScheduleError(f"section {NEW_SECTION!r} does not exist in the project")
    missing = []     # this command never creates a section
    render_report(out, plans, actions, "", problems)
    for line in clash_lines(plans):
        print(line, file=out)
    if problems:
        raise ScheduleError("; ".join(problems))
    if not apply:
        print("\nDRY RUN: no writes. Re-run with --apply to perform them.", file=out)
        return 0
    counts = at.execute(client, missing, actions, remote, checkpoint=at.first_task_checkpoint(client, out))
    print(f"\nApplied: created {counts.created}, updated {counts.updated}, skipped {counts.skipped}.", file=out)
    return 0
