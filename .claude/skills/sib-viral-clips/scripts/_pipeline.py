"""Shared plumbing for burn_captions.py, add_end_card.py, finish_clip.py and clip_words.py.

Every expected failure raises caption_logic.PipelineError; `guarded` turns it into a one-line
message on stderr and exit code 2 (no traceback). Nothing here overwrites an existing file.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import caption_logic as cl

CAPTION_KEYS = ("font", "fs", "cx", "maxw", "bottom_talk", "bottom_cut")


def guarded(fn):
    """Run fn(); PipelineError -> `error: ...` on stderr, exit code 2."""
    try:
        return fn()
    except cl.PipelineError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def probe_frames(path, fps=30) -> int:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=duration", "-of", "csv=p=0", "--", str(path)],
                             check=True, capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        raise cl.PipelineError("ffprobe not found on PATH") from None
    except subprocess.CalledProcessError as e:
        raise cl.PipelineError(f"ffprobe failed on {path}: {(e.stderr or '').strip()[:200]}") from None
    try:
        dur = float(out)
    except ValueError:
        raise cl.PipelineError(f"{path}: video duration is unreadable ({out or 'empty'!r})") from None
    frames = round(dur * fps) if math.isfinite(dur) else 0
    if frames < 1:
        raise cl.PipelineError(f"{path}: video duration is {out!r}, no frames to caption")
    return frames


def check_output(body, out):
    """Refuse an existing output (file, directory or symlink, even dangling), the body itself, a missing folder."""
    body, out = Path(body), Path(out)
    if out.is_symlink():
        raise cl.PipelineError(f"output {out} is a symlink: refusing to write through it")
    if os.path.lexists(out):
        raise cl.PipelineError(f"output {out} exists: refusing to overwrite; choose a new name")
    if body.exists() and out.resolve() == body.resolve():
        raise cl.PipelineError("output is the same file as the body: refusing to overwrite the Resolve render")
    if not out.resolve().parent.is_dir():
        raise cl.PipelineError(f"output folder {out.parent} does not exist")


def check_body(body):
    if not Path(body).is_file():
        raise cl.PipelineError(f"body video not found: {body}")


def write_new(path, text):
    """Write a new file atomically (temp file, then a hard link that fails if the name exists)."""
    path = Path(path)
    if os.path.lexists(path):
        raise cl.PipelineError(f"{path} exists: refusing to overwrite")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise cl.PipelineError(f"{path} exists: refusing to overwrite") from None
    finally:
        os.unlink(tmp)


def run(cmd, out=None):
    print(" ".join(cmd), file=sys.stderr)
    try:
        subprocess.run(cmd, check=True)
    except FileNotFoundError:
        raise cl.PipelineError(f"{cmd[0]} not found on PATH") from None
    except subprocess.CalledProcessError as e:
        if out is not None and os.path.lexists(out):
            os.unlink(out)          # check_output proved we created it
        raise cl.PipelineError(f"{cmd[0]} failed (exit {e.returncode}); see its output above") from None


def validate_layout(layout, *, captions: bool, card: bool):
    """Named errors for a layout that cannot drive the pipeline."""
    if not isinstance(layout, dict):
        raise cl.PipelineError("layout JSON must be an object")
    need = ["fmt", "W", "H"] + (["caption"] if captions else []) + (["end_card_image"] if card else [])
    for k in need:
        if k not in layout:
            raise cl.PipelineError(f"layout is missing key {k!r}")
    if layout["fmt"] not in cl.VIDEO_KBPS:
        raise cl.PipelineError(f"layout fmt must be 'V' or 'H', got {layout['fmt']!r}")
    for k in ("W", "H"):
        if isinstance(layout[k], bool) or not isinstance(layout[k], int) or layout[k] < 1:
            raise cl.PipelineError(f"layout {k} must be a positive integer")
    if captions:
        cap = layout["caption"]
        if not isinstance(cap, dict):
            raise cl.PipelineError("layout caption must be an object")
        for k in CAPTION_KEYS:
            if k not in cap:
                raise cl.PipelineError(f"layout caption is missing key {k!r}")
        if not Path(cap["font"]).is_file():
            raise cl.PipelineError(f"caption font not found: {cap['font']}")
    if card:
        img = str(layout["end_card_image"])
        if "path/to/" in img:
            raise cl.PipelineError(f"end_card_image is still the template placeholder ({img}); the cards live in "
                                   "~/Documents/Business/Software_in_Blue/IntroOutroTransitions/")
        if not Path(img).is_file():
            raise cl.PipelineError(f"end card image not found: {img}")
        from PIL import Image
        try:
            with Image.open(img) as im:
                size = im.size
        except OSError as e:
            raise cl.PipelineError(f"end card {img} is not a readable image: {e}") from None
        if size != (layout["W"], layout["H"]):
            raise cl.PipelineError(f"end card size {size[0]}x{size[1]} does not match the frame "
                                   f"{layout['W']}x{layout['H']}")


def finish(args, *, captions: bool, card: bool, loudnorm: bool):
    """Common driver: args has body, layout, out, words (optional), card (optional)."""
    check_body(args.body)
    check_output(args.body, args.out)
    try:
        layout = json.loads(Path(args.layout).read_text())
    except FileNotFoundError:
        raise cl.PipelineError(f"layout not found: {args.layout}") from None
    except ValueError as e:
        raise cl.PipelineError(f"layout {args.layout} is not valid JSON: {e}") from None
    if args.card:
        layout["end_card_image"] = args.card
    validate_layout(layout, captions=captions, card=card)
    fps = layout.get("fps", 30)
    body_frames = probe_frames(args.body, fps)

    words = None
    if captions or card:
        from caption_render import load_words
        wpath = args.words or (layout.get("caption") or {}).get("words_json")
        if not wpath:
            raise cl.PipelineError("no words JSON: pass --words or set caption.words_json in the layout")
        words = load_words(wpath)
    fade = cl.audio_fade(words[-1]["end"], body_frames / fps) if card else None

    with tempfile.TemporaryDirectory(prefix="sibcap_") as tmp:
        pattern, y = (None, 0)
        if captions:
            from caption_render import build_sequence
            pattern, y = build_sequence(layout, words, body_frames, tmp)
        cmd = cl.build_ffmpeg_cmd(
            body=args.body, out=args.out, fmt=layout["fmt"], body_frames=body_frames, fps=fps,
            overlay_pattern=pattern, overlay_y=y,
            card=layout["end_card_image"] if card else None,
            fade=fade, loudnorm=loudnorm)
        run(cmd, out=args.out)
    return 0
