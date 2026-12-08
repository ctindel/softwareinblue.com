"""Render the YouTube description (and the Hugo episode page body) from the published show template.

The template, the boilerplate sentence and the social block are show-wide text in episodes/_defaults.yaml
(`youtube_description:`), edited in one place. The episode supplies only the hook, the guest bio and the links
(see docs/podcast-episode-metadata.md). Placeholders are `{key}` as in posting.py, but strict: an unknown one is
an error (posting.py renders it as `<TBD: key>`, which must never reach a published description).

`render` returns the text and, per block, where it came from (the plan prints that). Raises DescriptionError
(a ValueError) naming the key when a required part is missing.
"""
from __future__ import annotations

import html
import re
import string
from dataclasses import dataclass
from typing import Any, Optional

from . import episode_schema, text_limits

TEMPLATE_KEYS = ("template", "boilerplate_intro", "social_block", "links_mentioned_header")
TARGETS = ("youtube", "hugo")  # the one line that differs: the Youtube URL (youtube_url.<target> in the defaults)
YOUTUBE_DESCRIPTION_MAX = text_limits.YOUTUBE_DESCRIPTION_MAX  # a Hugo page has no such limit
SPOTIFY_DESCRIPTION_MAX = 4000  # applies to the HTML as well as the text; Spotify silently drops a longer save
_HTTPS_URL = re.compile(r"https://[^\s<>\"]+")
TEMPLATE_PLACEHOLDERS = ("intro_hook", "guest_bio", "boilerplate_intro", "social_block", "chapters_block",
                         "links_mentioned_block")
BOILERPLATE_PLACEHOLDERS = ("episode_number",)
SHOW_WIDE = "show-wide (episodes/_defaults.yaml youtube_description."
CHAPTERS_HEADER = "Chapters:"


class DescriptionError(ValueError):
    """The description cannot be built; the message names the key to fix."""


@dataclass(frozen=True)
class Rendered:
    text: str
    sources: tuple[tuple[str, str], ...]  # (block, where it came from), in template order


def _section(meta: dict[str, Any], key: str) -> dict[str, Any]:
    """meta[key] as a mapping ({} when absent); anything else is a DescriptionError naming the key."""
    value = meta.get(key)
    if value is None or value == "":
        return {}
    if not isinstance(value, dict):
        raise DescriptionError(f"{key}: must be a mapping, got {value!r}")
    return value


def _fields(text: str) -> list[str]:
    return [f for _, f, _, _ in string.Formatter().parse(text) if f is not None]


def check_templates(block: Any) -> list[str]:
    """Problems in the `youtube_description` mapping of the defaults file (empty list = valid)."""
    if not isinstance(block, dict):
        return ["youtube_description: must be a mapping"]
    errors = [f"youtube_description.{k}: missing or not text" for k in TEMPLATE_KEYS
              if not isinstance(block.get(k), str) or not block[k].strip()]
    urls = block.get("youtube_url")
    if not isinstance(urls, dict):
        errors.append("youtube_description.youtube_url: must be a mapping with one URL per target "
                      f"({', '.join(TARGETS)})")
    else:
        errors += [f"youtube_description.youtube_url.{t}: missing or not text" for t in TARGETS
                   if not isinstance(urls.get(t), str) or not urls[t].strip()]
    for k, allowed in (("template", TEMPLATE_PLACEHOLDERS), ("boilerplate_intro", BOILERPLATE_PLACEHOLDERS),
                       ("social_block", ("youtube_url",)), ("links_mentioned_header", ())):
        if isinstance(block.get(k), str):
            try:
                bad = [f for f in _fields(block[k]) if f not in allowed]
            except ValueError as e:
                errors.append(f"youtube_description.{k}: bad placeholder syntax ({e})")
                continue
            errors += [f"youtube_description.{k}: unknown placeholder {{{f}}} (allowed: "
                       f"{', '.join(allowed) or 'none'})" for f in bad]
    return errors


_QUESTION_END = re.compile(r"\?[\"')\]\u201d\u2019]*$")  # a question mark, then optional closing quotes or brackets


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def _hook_and_bio(meta: dict[str, Any]) -> tuple[str, str, str, str]:
    """(hook, bio, hook source, bio source). Explicit youtube.* keys win, each on its own; whatever is missing
    comes from episode.long_description, whose first paragraph is the hook only when it is a question and more
    text follows."""
    yt = _section(meta, "youtube")
    ep = _section(meta, "episode")
    hook = str(yt.get("intro_hook") or "").strip()
    bio = str(yt.get("guest_bio") or "").strip()
    paras = _paragraphs(str(ep.get("long_description") or ""))
    derived_hook = derived_bio = ""
    if paras:
        if len(paras) > 1 and _QUESTION_END.search(paras[0]):
            derived_hook, derived_bio = paras[0], "\n\n".join(paras[1:])
        else:
            derived_bio = "\n\n".join(paras)
    if hook:
        hook_src = "youtube.intro_hook"
    else:
        hook = derived_hook
        hook_src = "derived: first paragraph of episode.long_description" if hook else ""
    if bio:
        bio_src = "youtube.guest_bio"
    else:
        bio = derived_bio
        bio_src = "derived: episode.long_description after the hook" if bio else ""
    return hook, bio, hook_src, bio_src


def link_lines(meta: dict[str, Any]) -> tuple[list[str], str]:
    """The 'Label: URL' (or bare URL) lines and the key they came from: youtube.links_mentioned, else
    episode.links_mentioned. Raises DescriptionError naming the key for a malformed entry. Shared with Spotify."""
    yt = _section(meta, "youtube")
    for key, raw in (("youtube.links_mentioned", yt.get("links_mentioned")),
                     ("episode.links_mentioned", _section(meta, "episode").get("links_mentioned"))):
        if not raw:
            continue
        if not isinstance(raw, list):
            raise DescriptionError(f"{key}: must be a list of 'Label: URL' text or {{label, url}} entries, got {raw!r}")
        lines = []
        for item in raw:
            if isinstance(item, dict):
                label, url = str(item.get("label") or "").strip(), str(item.get("url") or "").strip()
                if not label or not episode_schema.LINK_URL.match(url):
                    raise DescriptionError(f"{key}: entry {item!r} needs a label and an http(s) url")
                lines.append(f"{label}: {url}")
            elif isinstance(item, str) and episode_schema.LINK_URL.search(item):
                lines.append(item.strip())
            else:
                raise DescriptionError(f"{key}: entry {item!r} has no http(s) URL (use 'Label: https://...')")
        return lines, key
    return [], "episode.links_mentioned"


def _chapters(meta: dict[str, Any]) -> str:
    chapters = meta.get("chapters") or []
    if not _section(meta, "youtube").get("include_chapters") or not chapters:
        return ""
    lines = []
    for c in chapters:
        if not (isinstance(c, dict) and str(c.get("timestamp") or "").strip() and str(c.get("title") or "").strip()):
            raise DescriptionError(f"chapters: entry {c!r} needs a timestamp and a title (youtube.include_chapters is on)")
        lines.append(f"{c['timestamp']} - {c['title']}")
    return "\n".join([CHAPTERS_HEADER] + lines)


def _limit(text: str, target: str) -> str:
    problem = text_limits.description_problem(text) if target == "youtube" else None
    if problem:
        raise DescriptionError(f"{problem}. Shorten youtube.guest_bio or the links")
    return text


def _lf(text: str) -> str:
    """CRLF and lone CR become LF: a pasted bio must not carry carriage returns into the description or the page."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def render(meta: dict[str, Any], defaults: Optional[dict[str, Any]] = None, *, target: str = "youtube") -> Rendered:
    if target not in TARGETS:
        raise DescriptionError(f"unknown target {target!r} (known: {', '.join(TARGETS)})")
    yt = _section(meta, "youtube")
    override = _lf(str(yt.get("description_override") or "")).strip()
    if override:
        return Rendered(_limit(override, target), (("description", "youtube.description_override"),))
    number = _section(meta, "episode").get("number")
    if number in (None, ""):
        raise DescriptionError("episode.number is missing: the boilerplate needs the episode number")
    tpl = (defaults if defaults is not None else episode_schema.load_defaults()).get("youtube_description")
    problems = check_templates(tpl)
    if problems:
        raise DescriptionError("; ".join(problems))
    hook, bio, hook_src, bio_src = _hook_and_bio(meta)
    if not bio:
        raise DescriptionError("youtube.guest_bio is missing (and episode.long_description has no text to derive "
                               "it from): the guest bio is required; ask the owner, do not invent it")
    links, links_src = link_lines(meta)
    links_block = "\n\n".join([tpl["links_mentioned_header"].strip(), *links]) if links else ""
    chapters = _chapters(meta)
    values = {
        "intro_hook": hook,
        "guest_bio": bio,
        "boilerplate_intro": tpl["boilerplate_intro"].format(episode_number=number).strip(),
        "social_block": tpl["social_block"].format(youtube_url=tpl["youtube_url"][target]).strip(),
        "chapters_block": chapters,
        "links_mentioned_block": links_block,
    }
    text = re.sub(r"\n{3,}", "\n\n", _lf(tpl["template"].format_map(values))).strip()
    where = {
        "intro_hook": hook_src or "empty, omitted",
        "guest_bio": bio_src,
        "boilerplate_intro": SHOW_WIDE + "boilerplate_intro)",
        "social_block": SHOW_WIDE + "social_block)",
        "chapters_block": "youtube.include_chapters + chapters" if chapters else "empty, omitted (off by default)",
        "links_mentioned_block": links_src if links else "empty, omitted",
    }
    order = [f for f in _fields(tpl["template"]) if f in where]
    return Rendered(_limit(text, target), tuple((f, where[f]) for f in order))


def _link(match: "re.Match[str]") -> tuple[str, str]:
    """(url, trailing text): sentence punctuation and an unmatched closing bracket are not part of the URL."""
    url = match.group(0)
    end = len(url)
    while end and (url[end - 1] in ".,;:!?'\u201d\u2019" or
                   (url[end - 1] in ")]" and url[:end].count(url[end - 1]) > url[:end].count("([" [")]".index(url[end - 1])]))):
        end -= 1
    return url[:end], url[end:]


def _inline_html(text: str) -> str:
    out, pos = [], 0
    for m in _HTTPS_URL.finditer(text):
        url, tail = _link(m)
        href = html.escape(url, quote=False)  # no quote or angle bracket can be in a match
        out += [html.escape(text[pos:m.start()], quote=False), f'<a href="{href}">{href}</a>',
                html.escape(tail, quote=False)]
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out).replace("\n", "<br>")


def to_spotify_html(text: str) -> str:
    """A rendered description as Spotify's HTML editor takes it: one <p> per blank-line paragraph, https URLs linked.

    quote=False: Spotify's editor shows an encoded quote verbatim."""
    return "".join(f"<p>{_inline_html(p)}</p>" for p in _paragraphs(_lf(text)))


def spotify_problem(description_html: str) -> Optional[str]:
    """Why the description is too long for Spotify, or None.

    Conservative: refused when EITHER the visible text (paragraph and line breaks counted, entities decoded) or the
    HTML sent (markup counted) is over the limit. Lengths are UTF-16 units, as the browser counts them."""
    broken = description_html.replace("</p><p>", "\n\n").replace("<br>", "\n")
    text = text_limits.utf16_len(html.unescape(re.sub(r"<[^>]+>", "", broken)))
    markup = text_limits.utf16_len(description_html)
    if max(text, markup) > SPOTIFY_DESCRIPTION_MAX:
        return (f"the Spotify description is {text} characters of text and {markup} of HTML; Spotify's limit of "
                f"{SPOTIFY_DESCRIPTION_MAX} applies to each. Shorten youtube.guest_bio, the long_description or "
                "the links")
    return None


def spotify_html(meta: dict[str, Any]) -> str:
    """The description every Spotify path sends: the YouTube one, as HTML."""
    return to_spotify_html(render(meta, target="youtube").text)


def spotify_edit_html(meta: dict[str, Any]) -> str:
    """For replacing a published episode's description, which has no undo: refuse (DescriptionError) when it cannot
    be built, is too long, or would lose a link of episode.show_notes."""
    out = spotify_html(meta)
    if (problem := spotify_problem(out)):
        raise DescriptionError(problem)
    linked = set(re.findall(r'<a href="([^"]*)">', out))
    lost = []
    for note in _section(meta, "episode").get("show_notes") or []:
        urls = note.get("urls") if isinstance(note, dict) else None
        if not isinstance(urls, list):
            raise DescriptionError(f"episode.show_notes: entry {note!r} has no list of urls; cannot check it is kept")
        lost += [u for u in urls if html.escape(str(u).strip(), quote=False) not in linked]
    if lost:
        raise DescriptionError("the new description would drop show-note links: " + ", ".join(map(str, lost)) +
                               ". Add them to youtube.links_mentioned or episode.links_mentioned")
    return out
