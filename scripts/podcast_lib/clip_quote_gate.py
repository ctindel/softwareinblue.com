"""The clip quote gate: no clip is built, scheduled or published without an approved quote and its two quote cards.

A clip passes when, in episodes/Episode<NN>/SIB_E<NN>_metadata.yaml,
- clips[].overlay_text is set, at most QUOTE_MAX_CHARS characters and free of control characters (clip_llm rules);
- clips[].overlay_highlight is optional; when present it is a verbatim phrase of the quote (clip_llm rules, NFKC) of at
  most HIGHLIGHT_MAX_WORDS;
- both cards exist under hugosite/static/img/episode/Episode<NN>/Clip<K>/d2/.
Whether the quote is grounded in the transcript is checked where the quote is made (clip_llm.validate_quotes); this
gate checks that a quote was recorded at all. A clip that fails is refused with every missing piece named. The only way
past is the explicit --allow-missing-quote flag, which still prints what was skipped.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from scripts.podcast_lib import clip_llm

QUOTE_MAX_CHARS = 45          # the card's hard limit (clip_llm.QUOTE_MAX_CHARS is the looser LLM-draft limit)
CARD_FILES = ("short-tiktok-1080x1920-blue.png", "thumbnail-youtube-1920x1080-blue.png")
OVERRIDE_FLAG = "--allow-missing-quote"


class QuoteGateError(ValueError):
    pass


def card_dir(repo: Path, episode: int, clip: int) -> Path:
    return repo / "hugosite/static/img/episode" / f"Episode{episode:02d}" / f"Clip{clip}" / "d2"


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _is_png(path: Path) -> bool:
    """A card counts only as a regular file (not a symlink), not empty, that starts with the PNG signature."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as f:
            return f.read(len(PNG_MAGIC)) == PNG_MAGIC
    except OSError:
        return False


def clip_problems(meta: Optional[dict[str, Any]], episode: int, clip: int, repo: Path) -> list[str]:
    clips = meta.get("clips") if isinstance(meta, dict) else None
    entry = next((c for c in clips if isinstance(c, dict) and c.get("number") == clip), None) \
        if isinstance(clips, list) else None
    if entry is None:
        return [f"the episode metadata has no clip {clip} (or its clips list is malformed)"]
    problems: list[str] = []
    quote, highlight = entry.get("overlay_text"), entry.get("overlay_highlight")
    if not isinstance(quote, str) or not quote.strip():
        problems.append("no quote (clips[].overlay_text)")
    else:
        quote = quote.strip()
        if len(quote) > QUOTE_MAX_CHARS:
            problems.append(f"quote is {len(quote)} characters, over the {QUOTE_MAX_CHARS} maximum")
        problems += clip_llm._format_errors("quote", quote)
    if highlight in (None, ""):
        pass                    # optional: no YAML records it today; it is checked only when present
    elif not isinstance(highlight, str) or not highlight.strip():
        problems.append("highlight (clips[].overlay_highlight) is not text")
    elif isinstance(quote, str) and clip_llm._nfkc(highlight.strip()) not in clip_llm._nfkc(quote):
        problems.append(f"highlight {highlight!r} is not a verbatim phrase of the quote")
    elif len(highlight.split()) > clip_llm.HIGHLIGHT_MAX_WORDS:
        problems.append(f"highlight has more than {clip_llm.HIGHLIGHT_MAX_WORDS} words")
    for name in CARD_FILES:
        if not _is_png(card_dir(repo, episode, clip) / name):
            problems.append(f"quote card missing: {name}")
    return problems


def _load(repo: Path, episode: int) -> Optional[dict[str, Any]]:
    path = repo / "episodes" / f"Episode{episode:02d}" / f"SIB_E{episode:02d}_metadata.yaml"
    data = yaml.safe_load(path.read_text()) if path.is_file() else None
    return data if isinstance(data, dict) else None


def require(clips: Iterable[tuple[int, int]], repo: Path, *, allow: bool = False,
            meta: Optional[dict[str, Any]] = None, overridable: bool = True) -> None:
    """Raise QuoteGateError listing every (episode, clip) that fails. `meta` is the already loaded metadata of the
    one episode the caller works on; otherwise each episode's YAML is read from `repo`. `overridable` is False for the
    publish commands, which have no bypass flag."""
    loaded: dict[int, Optional[dict[str, Any]]] = {}
    lines: list[str] = []
    for episode, clip in sorted(set(clips)):
        if meta is not None:
            data = meta
        else:
            data = loaded[episode] if episode in loaded else loaded.setdefault(episode, _load(repo, episode))
        problems = clip_problems(data, episode, clip, repo) if data is not None else ["no episode metadata YAML"]
        if problems:
            lines.append(f"E{episode} clip {clip}: " + "; ".join(problems))
    if not lines:
        return
    if allow:
        print(f"quote gate overridden by {OVERRIDE_FLAG}; these clips have no approved quote and cards:\n  "
              + "\n  ".join(lines), file=sys.stderr)
        return
    raise QuoteGateError("quote gate: a clip needs an approved quote, a highlight and both quote cards before it is "
                         "built or published. Refused:\n  " + "\n  ".join(lines)
                         + ("\nFix the metadata and cards, or pass " + OVERRIDE_FLAG + " for a deliberate legacy bypass."
                            if overridable else "\nFix the metadata and cards; this command has no override."))
