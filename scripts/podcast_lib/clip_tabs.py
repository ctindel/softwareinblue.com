"""Check the burned-in speaker name tab of a rendered clip against who is speaking.

Why: nothing upstream guarantees the tab. E42 clip 14 V had three tabs stacked for the whole clip, other clips
showed the wrong speaker for a few seconds, and some had a first name only or no tab. Owner rule: exactly one tab,
the active speaker's FIRST AND LAST name, switching no earlier than PRE_S before and no later than LAG_S after the
speaker changes (the previous speaker's tab may linger for LAG_S, the next speaker's may appear PRE_S early). The
previous speaker's name only counts as lingering if that speaker stopped no more than LAG_S before the segment began; a
blank tab is fine for the first LAG_S of any segment (including the first one of the clip). A segment of MIN_OWN_S or
more must show its own name at some sample in [start, end + OWN_AFTER_S): the pre-roll does not count (the name shown
only before the turn, with another name for the whole turn, is a wrong tab), nor does a name long after the turn. In a
gap the name of anyone speaking within LAG_S either side may stay up. Any other name, an unknown name or two names
fails. A known name inside another known name ("Ann Lee" in "Jo Ann Lee") is not an overprint.

check_name_tab samples the tab region every STEP_S and at the start, middle and end of each speaker segment, reads it with an OCR backend (macOS
Vision, or comparison against clean tab images) and returns a list of problems; empty means the tab is right.
    python3 -m scripts.podcast_lib.clip_tabs check-clip-tabs --clip SIB_E42_clip14V.mp4 --box x,y,w,h \\
        --audio chad=...chad_audio.wav --audio steve=...steve_audio.wav --meta SIB_E42_metadata.yaml
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, TextIO

import yaml
from PIL import Image, ImageChops

from scripts.podcast_lib import speaker_map
from scripts.podcast_lib.clip_files import FFProbeError, probe_video
from scripts.podcast_lib.secrets_env import subprocess_env
from scripts.podcast_lib.speaker_map import SpeakerError, tab_name

STEP_S = 0.25
LAG_S = 1.0                 # the tab may follow a speaker change up to this late
PRE_S = 0.5                 # the tab may show the next speaker up to this early
EPS = 1e-9
OWN_AFTER_S = 0.5           # the own name may still first show this long after the segment ended
MIN_OWN_S = 0.8             # a segment this long must show its own name at least once
PIXEL_DELTA = 60            # grey-level difference that counts as a changed pixel
CLEAN_FRACTION = 0.01       # at most this share of changed pixels still counts as the same tab image
VISION_SRC = Path(__file__).with_name("vision_ocr.swift")
VISION_CACHE = Path.home() / ".cache" / "sib" / "vision_ocr"
Box = tuple[int, int, int, int]   # x, y, width, height of the tab region in the clip's pixels
Ocr = Callable[[Image.Image], list[str]]
FrameAt = Callable[[Path, float, Box], Image.Image]


class TabCheckError(ValueError):
    """The check could not be run (no OCR backend, unreadable frame, empty timeline). Never treated as a pass."""


_norm = speaker_map.norm_name   # case, accents, spaces, apostrophes, hyphens and punctuation do not matter


def _matches(line: str, name: str) -> bool:
    """Exact after case, whitespace and punctuation only: a title, an extra or a missing token, or a misread letter is a wrong tab."""
    return _norm(line) == _norm(name)


def _is_overprint(lines: Sequence[str], known: Sequence[str]) -> bool:
    """More than one line, or one line that is not a known name and holds two different known names.

    A known name nested inside another one ("annlee" in "joannlee") only counts as a second name when it also appears
    outside the longer one, so equality is checked first and nested names are dropped before counting.
    """
    if len(lines) > 1:
        return True
    if not lines or any(_norm(lines[0]) == k for k in known):
        return False
    found = {k for k in known if k and k in _norm(lines[0])}
    return len({k for k in found if not any(k != o and k in o for o in found)}) > 1


def _tab_of(seg: dict[str, Any]) -> str:
    return seg.get("tab") or tab_name(seg["speaker"])


def ffmpeg_frame(clip: Path, t: float, box: Box) -> Image.Image:
    x, y, w, h = box
    argv = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(clip), "-frames:v", "1",
            "-vf", f"crop={w}:{h}:{x}:{y}", "-f", "image2pipe", "-c:v", "png", "-"]
    try:
        proc = subprocess.run(argv, capture_output=True, env=subprocess_env(), timeout=120, stdin=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise TabCheckError(f"ffmpeg could not read {clip.name}: {e}") from e
    if proc.returncode != 0 or not proc.stdout:
        raise TabCheckError(f"no frame at {t:.2f} s in {clip.name} (box {box}): "
                            f"{proc.stderr.decode(errors='replace').strip()[-200:]}")
    return Image.open(io.BytesIO(proc.stdout)).convert("RGB")


_vision_bin: Optional[Path] = None


def _build_vision_helper(cache: Path, run: Callable[..., Any] = subprocess.run) -> None:
    """Compile the helper in a private (0700) directory and move it into place, so a half-written file is never run."""
    work: Optional[Path] = None
    try:
        cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(cache.parent, 0o700)   # the helper is run later: nobody else may be able to replace it
        work = Path(tempfile.mkdtemp(prefix="vision-build-", dir=cache.parent))   # mkdtemp creates it 0700
        out = work / cache.name
        run(["swiftc", "-O", str(VISION_SRC), "-o", str(out)], check=True, capture_output=True, timeout=300,
            stdin=subprocess.DEVNULL)
        if not out.is_file():
            raise TabCheckError("swiftc produced no Vision helper")
        os.chmod(out, 0o700)
        os.replace(out, cache)
    except (OSError, subprocess.SubprocessError) as e:   # FileNotFoundError (no swiftc) is an OSError
        raise TabCheckError(f"cannot build the macOS Vision helper (needs swiftc and a writable {cache.parent}): "
                            f"{e}") from e
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)


def _helper_trusted(binary: Path) -> bool:
    """True if the cached helper is a regular file owned by this user, not group/world writable, in a directory owned
    by this user that nobody else can enter or write (0700). Anything else is never executed, only rebuilt."""
    try:
        f, d = binary.lstat(), binary.parent.lstat()
    except OSError:
        return False
    uid = os.getuid()
    return (stat.S_ISREG(f.st_mode) and f.st_uid == uid and not f.st_mode & 0o022
            and stat.S_ISDIR(d.st_mode) and d.st_uid == uid and not d.st_mode & 0o077)


def _helper_runs(binary: Path) -> bool:
    """True if the cached helper is trusted and really executes (a stale, truncated or wrong-architecture file does not)."""
    if not _helper_trusted(binary):
        return False
    with tempfile.TemporaryDirectory() as d:
        png = Path(d) / "blank.png"
        Image.new("RGB", (16, 16), "white").save(png)
        try:
            proc = subprocess.run([str(binary), str(png)], capture_output=True, timeout=30,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return False
    return proc.returncode == 0


def _vision_available() -> bool:
    return sys.platform == "darwin" and (shutil.which("swiftc") is not None or _helper_runs(VISION_CACHE))


def vision_ocr(image: Image.Image) -> list[str]:
    """Text lines macOS Vision reads in `image` (needs swiftc; compiled once per machine into ~/.cache)."""
    global _vision_bin
    if _vision_bin is None or _vision_bin != VISION_CACHE or not _helper_trusted(_vision_bin):
        if not _helper_trusted(VISION_CACHE) or VISION_CACHE.stat().st_mtime < VISION_SRC.stat().st_mtime:
            _build_vision_helper(VISION_CACHE)   # an untrusted file is replaced, never run
            if not _helper_trusted(VISION_CACHE):
                raise TabCheckError(f"the Vision helper {VISION_CACHE} is not owned by you, is writable by others or is "
                                    f"in a shared directory after the rebuild; fix the permissions of {VISION_CACHE.parent}")
        _vision_bin = VISION_CACHE
    if image.height < 160:   # Vision reads small text badly
        image = image.resize((round(image.width * 160 / image.height), 160), Image.LANCZOS)
    with tempfile.TemporaryDirectory() as d:
        png = Path(d) / "tab.png"
        image.save(png)
        try:
            proc = subprocess.run([str(_vision_bin), str(png)], capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            raise TabCheckError(f"the Vision helper {_vision_bin} cannot run (delete it and rebuild with swiftc): "
                                f"{e}") from e
    if proc.returncode != 0:
        raise TabCheckError(f"Vision OCR failed: {proc.stderr.strip()[-200:]}")
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def _changed(a: Image.Image, b: Image.Image) -> float:
    b = b.convert("RGB").resize(a.size) if b.size != a.size else b.convert("RGB")
    diff = ImageChops.difference(a.convert("RGB"), b).convert("L").point(lambda v: 255 if v > PIXEL_DELTA else 0)
    return diff.histogram()[255] / (a.width * a.height)


def template_ocr(templates: dict[str, Image.Image], blank: Image.Image) -> Ocr:
    """Fallback backend: compare the tab pixels with a clean tab image per name and with an empty tab.

    Returns [name] for a clean match, [] for an empty tab, and a placeholder that matches no name for anything else
    (overprint, garble, wrong font), so it fails the check instead of passing.
    """
    def read(image: Image.Image) -> list[str]:
        image = image.convert("RGB")
        if _changed(image, blank) <= CLEAN_FRACTION:
            return []
        scored = sorted((_changed(image, tpl), name) for name, tpl in templates.items())
        if scored and scored[0][0] <= CLEAN_FRACTION:
            return [scored[0][1]]
        return ["<unrecognised tab>"]
    return read


def last_video_frame_s(clip: Path) -> float:
    """Presentation time of the last frame of the first video stream (the container can be longer than the video)."""
    argv = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
            str(clip)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, env=subprocess_env(), timeout=120,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise TabCheckError(f"ffprobe could not read the frames of {clip.name}: {e}") from e
    times = []
    for ln in proc.stdout.split():
        try:
            times.append(float(ln.strip(",")))
        except ValueError:
            continue
    if proc.returncode != 0 or not times:
        raise TabCheckError(f"ffprobe found no video frames in {clip.name}: {(proc.stderr or '').strip()[-200:]}")
    return math.floor(max(times) * 1000) / 1000


def _sample_times(timeline: Sequence[dict[str, Any]], duration_s: float,
                  last_frame_s: Optional[float] = None) -> list[float]:
    times = {round(k * STEP_S, 3) for k in range(0, int(duration_s / STEP_S) + 1)}
    for seg in timeline:
        s, e = seg["start"], seg["end"]
        times.update(round(t, 3) for t in (s - PRE_S - 0.05, s, s + 0.05, s + LAG_S + 0.05, (s + e) / 2, e - 0.1))
    if last_frame_s is not None:   # nothing to look at after the last video frame
        times = {min(t, last_frame_s) for t in times if t < duration_s}
    return sorted(t for t in times if 0 <= t < duration_s or t == last_frame_s)


def check_name_tab(clip: Path, box: Box, timeline: Sequence[dict[str, Any]], *, duration_s: float,
                   ocr: Ocr, frame_at: Optional[FrameAt] = None, known_names: Sequence[str] = (),
                   last_frame_s: Optional[float] = None) -> list[str]:
    """Problems found in the clip's name tab (empty list: the tab is right). Raises TabCheckError if it cannot look.

    known_names are the tab names of everyone who could appear (all hosts and the guest), so a second name from
    someone who does not speak in this clip is still recognised as a name. last_frame_s is the time of the last
    video frame (probed from the clip when the real frame reader is used): sample times are clamped to it.
    """
    if not timeline:
        raise TabCheckError("the speaker timeline is empty; cannot say which name the tab should show")
    if last_frame_s is None and frame_at is None:
        last_frame_s = last_video_frame_s(clip)
    frame_at = frame_at or ffmpeg_frame
    segs = sorted(timeline, key=lambda s: s["start"])
    names = sorted({*known_names, *(_tab_of(s) for s in segs)})
    known = [_norm(n) for n in names]
    own = [False] * len(segs)
    problems: list[str] = []
    for t in _sample_times(segs, duration_s, last_frame_s):
        lines = [ln for ln in ocr(frame_at(clip, t, box)) if _norm(ln)]
        if _is_overprint(lines, known):
            problems.append(f"{t:.2f} s: more than one name visible ({' | '.join(lines)})")
            continue
        shown = lines[0] if lines else None
        if shown is not None:   # a name counts as a segment's own name inside [start, end + OWN_AFTER_S)
            for k, seg in enumerate(segs):
                if seg["start"] - EPS <= t < seg["end"] + OWN_AFTER_S - EPS and _matches(shown, _tab_of(seg)):
                    own[k] = True
        idx = next((i for i, s in enumerate(segs) if s["start"] <= t < s["end"]), None)
        if idx is None:   # nobody clearly speaking: nothing, or the name of someone active within LAG_S, may stay up
            if shown is None:
                continue
            before = next((s for s in reversed(segs) if s["end"] <= t), None)
            after = next((s for s in segs if s["start"] > t), None)
            near = [s for s in segs if s["start"] <= t + LAG_S + EPS and s["end"] >= t - LAG_S - EPS]
            allowed = [_tab_of(s) for s in (before, after, *near) if s]
            if not any(_matches(shown, n) for n in names):
                problems.append(f"{t:.2f} s: {shown!r} is not a known tab name (nobody is clearly speaking)")
            elif not any(_matches(shown, n) for n in allowed):
                problems.append(f"{t:.2f} s: {shown!r} is not the speaker before or after this gap or anyone "
                                f"speaking within {LAG_S:g} s ({' / '.join(dict.fromkeys(allowed))})")
            continue
        want = _tab_of(segs[idx])
        if shown is not None and _matches(shown, want):
            continue
        prev = (_tab_of(segs[idx - 1])   # lingers only if that speaker stopped no more than LAG_S before this turn
                if idx > 0 and segs[idx]["start"] - segs[idx - 1]["end"] <= LAG_S + EPS else None)
        nxt = _tab_of(segs[idx + 1]) if idx + 1 < len(segs) else None
        lag_ok = t - segs[idx]["start"] <= LAG_S + EPS   # the tab may take up to LAG_S to follow a change
        if shown is None or (prev and lag_ok and _matches(shown, prev)):
            if shown is None and not lag_ok:
                problems.append(f"{t:.2f} s: no name on the tab while {want} speaks")
            continue
        if nxt and segs[idx + 1]["start"] - t <= PRE_S + EPS and _matches(shown, nxt):
            continue   # the tab may show the next speaker up to PRE_S before the change
        lag = prev is not None and _matches(shown, prev)
        problems.append(f"{t:.2f} s: expected {want}, saw {shown!r}"
                        + (f" (name lags the change at {segs[idx]['start']:.2f} s by more than {LAG_S:g} s)"
                           if lag else ""))
    for seg, shown_own in zip(segs, own):
        if seg["end"] - seg["start"] >= MIN_OWN_S and not shown_own:
            problems.append(f"{seg['start']:.2f}-{seg['end']:.2f} s: {_tab_of(seg)} speaks but the tab never shows "
                            f"that name between its start and {OWN_AFTER_S:g} s after it ends")
    return problems


def _load_timeline(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise TabCheckError(f"--timeline {path.name} is not valid JSON: {e}") from e
    if not isinstance(data, list):
        raise TabCheckError(f"--timeline {path.name} must be a JSON list of {{start, end, speaker}}")
    for i, seg in enumerate(data):
        bad = (None if isinstance(seg, dict) else "is not an object")
        if bad is None:
            missing = [k for k in ("start", "end", "speaker") if k not in seg]
            nums = all(isinstance(seg.get(k), (int, float)) and not isinstance(seg.get(k), bool)
                       for k in ("start", "end"))
            if missing:
                bad = f"lacks {', '.join(missing)}"
            elif not nums or not isinstance(seg["speaker"], str) or not seg["speaker"].strip():
                bad = "needs numeric start and end and a speaker name"
            elif "tab" in seg and (not isinstance(seg["tab"], str) or not seg["tab"].strip()):
                bad = "has a tab that is not a non-empty text"
            elif seg["end"] <= seg["start"]:
                bad = "has an end that is not after its start"
        if bad:
            raise TabCheckError(f"--timeline {path.name} entry {i} {bad}")
    return data


def _parse_box(text: str) -> Box:
    try:
        x, y, w, h = (int(v) for v in text.split(","))
    except ValueError as e:
        raise argparse.ArgumentTypeError("box is x,y,w,h in pixels") from e
    if w <= 0 or h <= 0 or x < 0 or y < 0:
        raise argparse.ArgumentTypeError("box needs x,y >= 0 and w,h > 0")
    return x, y, w, h


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clip_tabs", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check-clip-tabs", help="fail if the clip's name tab is wrong, stacked, missing or late")
    chk.add_argument("--clip", type=Path, required=True)
    chk.add_argument("--box", type=_parse_box, required=True, help="tab region x,y,w,h in the clip's pixels")
    src = chk.add_mutually_exclusive_group(required=True)
    src.add_argument("--timeline", type=Path, help="JSON list of {start,end,speaker} with full names")
    src.add_argument("--audio", action="append", metavar="FIRST=PATH",
                     help="per-person audio aligned to the clip (needs --meta); repeat per person")
    chk.add_argument("--meta", type=Path, help="episode metadata YAML (hosts, guest) to expand first names")
    chk.add_argument("--duration", type=float, default=None, help="clip seconds (default: ffprobe)")
    chk.add_argument("--templates", type=Path, default=None,
                     help="folder of clean tab images '<Full Name>.png' plus blank.png, for the fallback backend")
    chk.add_argument("--ocr", choices=("auto", "vision", "template"), default="auto")
    return parser


def _backend(args: argparse.Namespace) -> Ocr:
    if args.ocr == "vision":
        if not _vision_available():
            raise TabCheckError("macOS Vision is not available (needs macOS and swiftc)")
        return vision_ocr
    if args.ocr == "auto" and _vision_available():
        return vision_ocr
    if not args.templates or not (args.templates / "blank.png").is_file():
        raise TabCheckError("no OCR backend: macOS Vision needs macOS and swiftc, and there is no --templates "
                            "folder with blank.png; cannot check the tab (this is a failure, not a pass)")
    tpl = {p.stem: Image.open(p).convert("RGB") for p in args.templates.glob("*.png") if p.stem != "blank"}
    return template_ocr(tpl, Image.open(args.templates / "blank.png").convert("RGB"))


def main(argv: Optional[Sequence[str]] = None, *, ocr: Optional[Ocr] = None, frame_at: Optional[FrameAt] = None,
         out: Optional[TextIO] = None, err: Optional[TextIO] = None) -> int:
    args = build_parser().parse_args(argv)
    out, err = out or sys.stdout, err or sys.stderr
    try:
        meta = (yaml.safe_load(args.meta.read_text()) or {}) if args.meta else None
        known = list(speaker_map.tab_names(meta).values()) if meta else []
        if args.timeline:
            timeline = _load_timeline(args.timeline)
            if meta:   # the metadata's tab names (overrides) apply unless the segment sets its own
                tabs = speaker_map.tab_names(meta)
                timeline = [{**seg, "tab": tabs[seg["speaker"]]} if "tab" not in seg and seg["speaker"] in tabs
                            else seg for seg in timeline]
        else:
            if meta is None:
                raise TabCheckError("--audio needs --meta to expand first names to full names")
            audio = {}
            for item in args.audio:
                first, _, path = item.partition("=")
                if not first or not path:
                    raise TabCheckError(f"--audio wants FIRST=PATH, got {item!r}")
                audio[first] = Path(path)
            timeline = speaker_map.speaker_timeline(audio, meta)
        duration = args.duration
        if duration is None:
            duration = probe_video(args.clip).duration_s
        problems = check_name_tab(args.clip, args.box, timeline, duration_s=duration, ocr=ocr or _backend(args),
                                  frame_at=frame_at, known_names=known)
    except (TabCheckError, SpeakerError, FFProbeError, OSError, ValueError) as e:
        print(f"tab check could not run: {e}", file=err)
        return 1
    if problems:
        print(f"TAB CHECK FAILED for {args.clip.name}: {len(problems)} problem(s)", file=err)
        for p in problems[:20]:
            print(f"  {p}", file=err)
        return 1
    print(f"tab check OK for {args.clip.name}: one correct full-name tab for {len(timeline)} speaker segment(s)",
          file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
