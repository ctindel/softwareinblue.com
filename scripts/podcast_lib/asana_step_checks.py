"""Machine checks behind `asana_tracking complete-step`: each returns one line of evidence or raises CheckFailed.

Steps before the push (guest-page, episode-page) are checked in the working tree (`src.local`), because site-deploy
requires them; site-deploy and linkedin-text are checked on origin/main (after a fetch), so a push is ticked only on
what is actually on main, and site-deploy repeats the page and guest checks there. HTTP reads are plain GETs that follow redirects. Feeds are scanned with regular expressions (no
XML parser on untrusted input).
"""
from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path
from typing import Optional, Protocol
from urllib.parse import parse_qs, urlsplit

import httpx
import yaml

# exactly what amplify.yml curls; a cache-busted fetch can show a new item minutes earlier
ANCHOR_RSS_URL = "https://anchor.fm/s/554c0a2c/podcast/rss"
PODTRAC_FEED_URL = "https://softwareinblue.com/anchor_podtrac_rss.xml"
SITE = "https://softwareinblue.com"
JPEG_MAGIC = b"\xff\xd8\xff"
GIT_TIMEOUT_S = 120
HTTP_TIMEOUT_S = 30


class CheckFailed(Exception):
    """The step is not done (or cannot be checked). The message names what is missing."""


class Sources(Protocol):
    local: "Sources"            # the working tree view (itself for the working tree)

    def show(self, path: str) -> Optional[bytes]: ...
    def ls(self, directory: str) -> list[str]: ...
    def last_commit(self, path: str) -> Optional[str]: ...
    def http_get(self, url: str) -> tuple[int, str, bytes]: ...


def _http_get(url: str) -> tuple[int, str, bytes]:
    try:
        resp = httpx.get(url, follow_redirects=True, timeout=HTTP_TIMEOUT_S,
                         headers={"User-Agent": "sib-release-check"})
    except httpx.HTTPError as e:
        raise CheckFailed(f"GET {url} failed: {type(e).__name__}") from e
    return resp.status_code, str(resp.url), resp.content


class WorkTreeSources:
    """Files as they are in the working tree of `repo` (not yet pushed)."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo.resolve()
        self.local = self

    def _path(self, rel: str) -> Path:
        p = (self.repo / rel).resolve()
        if self.repo not in p.parents:
            raise CheckFailed(f"{rel} is outside the repository")
        return p

    def show(self, path: str) -> Optional[bytes]:
        p = self._path(path)
        return p.read_bytes() if p.is_file() else None

    def ls(self, directory: str) -> list[str]:
        d = self._path(directory)
        return sorted(f"{directory.rstrip('/')}/{c.name}" for c in d.iterdir()) if d.is_dir() else []

    def last_commit(self, path: str) -> Optional[str]:
        return None

    def http_get(self, url: str) -> tuple[int, str, bytes]:
        return _http_get(url)


class GitSources:
    """origin/main of the repo at `repo`, fetched once on creation, plus httpx for HTTP; `local` is the working
    tree."""

    REF = "origin/main"

    def __init__(self, repo: Path, *, fetch: bool = True) -> None:
        self.repo = repo
        self.local = WorkTreeSources(repo)
        if fetch:
            r = self._git("fetch", "-q", "origin", "main")
            if r.returncode != 0:
                err = " ".join(r.stderr.decode("utf-8", "replace").split())[:200]
                raise CheckFailed(f"git fetch origin main failed ({err or 'exit ' + str(r.returncode)}); "
                                  "refusing to check a stale origin/main")

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True,
                                  timeout=GIT_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired as e:
            raise CheckFailed(f"git {args[0]} timed out after {GIT_TIMEOUT_S}s") from e

    def show(self, path: str) -> Optional[bytes]:
        r = self._git("show", f"{self.REF}:{path}")
        return r.stdout if r.returncode == 0 else None

    def ls(self, directory: str) -> list[str]:
        r = self._git("ls-tree", "--name-only", self.REF, directory.rstrip("/") + "/")
        if r.returncode != 0:
            raise CheckFailed(f"cannot list {directory} on {self.REF}")
        return sorted(r.stdout.decode().split())

    def last_commit(self, path: str) -> Optional[str]:
        r = self._git("log", "-1", "--format=%H", self.REF, "--", path)
        sha = r.stdout.decode().strip() if r.returncode == 0 else ""
        return sha or None

    def http_get(self, url: str) -> tuple[int, str, bytes]:
        return _http_get(url)


# ---- helpers ------------------------------------------------------------------------------------------------------

def _meta(src: Sources, ep: int) -> dict:
    path = f"episodes/Episode{ep}/SIB_E{ep}_metadata.yaml"
    raw = src.show(path)
    if raw is None:
        raise CheckFailed(f"{path} not found")
    return (yaml.safe_load(raw) or {}).get("episode") or {}


def youtube_id(src: Sources, ep: int) -> str:
    url = ((_meta(src, ep).get("links") or {}).get("youtube_full") or "").strip()
    parts = urlsplit(url)
    vid = parts.path.strip("/") if parts.hostname == "youtu.be" else (parse_qs(parts.query).get("v") or [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        raise CheckFailed(f"episode {ep} metadata has no YouTube id in links.youtube_full")
    return vid


def guest_slug(src: Sources, ep: int) -> str:
    slug = ((_meta(src, ep).get("guest") or {}).get("slug") or "").strip()
    if not re.fullmatch(r"[a-z0-9-]+", slug):
        raise CheckFailed(f"episode {ep} metadata has no guest slug")
    return slug


def _get(src: Sources, url: str) -> tuple[str, str]:
    status, final, body = src.http_get(url)
    if status != 200:
        raise CheckFailed(f"GET {url} returned HTTP {status}")
    return final, body.decode("utf-8", "replace")


def find_item(feed: str, ep: int) -> Optional[str]:
    """The <item> for episode `ep`: itunes:episode equal to ep, else a title starting 'Episode <ep>' or '#<ep>'."""
    items = re.findall(r"<item\b.*?</item>", feed, re.S)
    for it in items:
        m = re.search(r"<itunes:episode>\s*(\d+)\s*</itunes:episode>", it)
        if m and int(m.group(1)) == ep:
            return it
    title_re = re.compile(rf"<title>\s*(?:<!\[CDATA\[)?\s*(?:Episode\s+|#){ep}(?!\d)")
    return next((it for it in items if title_re.search(it)), None)


def _title(item: str) -> str:
    m = re.search(r"<title>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</title>", item, re.S)
    return " ".join((m.group(1) if m else "").split())[:120]


def _feed_item(src: Sources, url: str, ep: int) -> str:
    _, feed = _get(src, url)
    item = find_item(feed, ep)
    if item is None:
        raise CheckFailed(f"{url} has no item for episode {ep}")
    return item


# ---- the checks ---------------------------------------------------------------------------------------------------

def check_anchor_feed(src: Sources, ep: int) -> str:
    item = _feed_item(src, ANCHOR_RSS_URL, ep)
    return f"{ANCHOR_RSS_URL} has '{_title(item)}' (itunes:episode {ep})"


def _guest_files(src: Sources, ep: int, where: str) -> str:
    slug = guest_slug(src, ep)
    page = f"hugosite/content/guest/{slug}.md"
    photo = f"hugosite/static/img/guest/{slug}.jpg"
    if src.show(page) is None:
        raise CheckFailed(f"{page} is not in {where}")
    for other in src.ls("hugosite/content/episode"):
        m = re.fullmatch(r"hugosite/content/episode/episode(\d+)\.md", other)
        if not m or int(m.group(1)) == ep:
            continue
        g = re.search(r"^guests\s*=\s*\[(.*?)\]", (src.show(other) or b"").decode("utf-8", "replace"), re.M)
        if g and f'"{slug}"' in g.group(1):
            return f"returning guest (also on episode {int(m.group(1))}); {page} in {where}"
    data = src.show(photo)
    if data is None:
        raise CheckFailed(f"{photo} is not in {where}")
    if not data.startswith(JPEG_MAGIC):
        raise CheckFailed(f"{photo} is not a JPEG (magic bytes); convert it, do not rename")
    return f"new guest: {page} and {photo} (real JPEG) in {where}"


def check_guest_page(src: Sources, ep: int) -> str:
    return _guest_files(src.local, ep, "the working tree")


def _page(src: Sources, ep: int, where: str) -> str:
    vid = youtube_id(src, ep)
    path = f"hugosite/content/episode/episode{ep}.md"
    raw = src.show(path)
    if raw is None:
        raise CheckFailed(f"{path} is not in {where}")
    fm = front_matter(raw.decode("utf-8", "replace"), path)
    if fm.get("youtube") != vid:
        raise CheckFailed(f"{path} in {where}: front matter youtube is {fm.get('youtube')!r}, "
                          f"not the metadata's YouTube id {vid}")
    aliases = fm.get("aliases") or []
    if not isinstance(aliases, list) or not ({f"/{ep}", f"/{ep}/"} & set(aliases)):
        raise CheckFailed(f"{path} in {where}: front matter aliases {aliases!r} have no /{ep}")
    return f"{path} has youtube = {vid} and alias /{ep} in {where}"


def front_matter(text: str, path: str) -> dict:
    """The TOML front matter between the leading `+++` lines of a Hugo page."""
    m = re.match(r"\+\+\+\s*\n(.*?)\n\+\+\+\s*(\n|$)", text, re.S)
    if not m:
        raise CheckFailed(f"{path} has no +++ TOML front matter")
    try:
        return tomllib.loads(m.group(1))
    except tomllib.TOMLDecodeError as e:
        raise CheckFailed(f"{path} front matter is not valid TOML: {e}") from None


def check_episode_page(src: Sources, ep: int) -> str:
    return _page(src.local, ep, "the working tree")


def check_site_deploy(src: Sources, ep: int) -> str:
    """origin/main has the page with the right YouTube id and the guest files; evidence names the commit."""
    _page(src, ep, "origin/main")
    guest = _guest_files(src, ep, "origin/main")
    path = f"hugosite/content/episode/episode{ep}.md"
    sha = src.last_commit(path)
    if not sha:
        raise CheckFailed(f"no commit on origin/main touches {path}")
    return f"origin/main commit {sha} has {path} (YouTube id checked); guest: {guest}"


def site_page_re(ep: int) -> re.Pattern:
    """The episode page on the site's own hosts only."""
    return re.compile(rf"https://(?:www\.)?softwareinblue\.com/episode{ep}/?")


def check_amplify_build(src: Sources, ep: int) -> str:
    vid = youtube_id(src, ep)
    page_url = f"{SITE}/episode{ep}/"
    final, body = _get(src, page_url)
    if not site_page_re(ep).fullmatch(final):
        raise CheckFailed(f"{page_url} ended on {final}, not the site's /episode{ep}/ page")
    embed = re.compile(r"<iframe\b[^>]*\bsrc=[\"'](?:https?:)?//(?:www\.)?youtube(?:-nocookie)?\.com/embed/"
                       + re.escape(vid) + r"(?:[?\"'])", re.I)
    if not embed.search(body):
        raise CheckFailed(f"{page_url} has no YouTube embed iframe for {vid} (old build still live?)")
    alias_url = f"{SITE}/{ep}/"
    try:
        alias_final, alias_body = _get(src, alias_url)
    except CheckFailed as e:
        raise CheckFailed(f"alias /{ep}/: {e}") from None
    target = site_page_re(ep)
    refresh = re.search(r'http-equiv="refresh"\s+content="\d+;\s*url=([^"]+)"', alias_body)
    if not (target.fullmatch(alias_final) or (refresh and target.fullmatch(refresh.group(1).strip()))):
        raise CheckFailed(f"alias /{ep}/ does not redirect to https://(www.)softwareinblue.com/episode{ep}/")
    return f"{final} returns 200 and embeds {vid}; /{ep}/ redirects to /episode{ep}/"


def check_podtrac_feed(src: Sources, ep: int) -> str:
    item = _feed_item(src, PODTRAC_FEED_URL, ep)
    m = re.search(r'<enclosure\b[^>]*\burl="([^"]+)"', item)
    host = urlsplit(m.group(1)).hostname if m else None
    if host != "dts.podtrac.com":
        raise CheckFailed(f"{PODTRAC_FEED_URL} item for episode {ep} has no dts.podtrac.com enclosure "
                          f"(host {host})")
    return f"{PODTRAC_FEED_URL} has '{_title(item)}' with a dts.podtrac.com enclosure"


def check_linkedin_text(src: Sources, ep: int) -> str:
    path = f"episodes/Episode{ep}/LINKEDIN-POST-TEXT.md"
    if src.show(path) is None:
        raise CheckFailed(f"{path} is not on origin/main")
    sha = src.last_commit(path) or "unknown"
    return f"{path} on origin/main (commit {sha}); approved by owner (--approved-by owner)"


CHECKS = {
    "anchor-feed": check_anchor_feed,
    "guest-page": check_guest_page,
    "episode-page": check_episode_page,
    "site-deploy": check_site_deploy,
    "amplify-build": check_amplify_build,
    "podtrac-feed": check_podtrac_feed,
    "linkedin-text": check_linkedin_text,
}
