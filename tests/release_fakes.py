"""Fakes shared by the release-engine tests: no network, git, aws or browser."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.podcast_lib.release.context import Context, RunResult

T0 = datetime(2026, 12, 5, 15, 0, 0, tzinfo=timezone.utc)
ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
PODCAST_NS = "https://podcastindex.org/namespace/1.0"


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def tick(self, seconds: int) -> None:
        self.t += timedelta(seconds=seconds)


def rss(items: list[dict]) -> str:
    """Minimal Anchor-shaped feed. item keys: title, guid, url, episode and transcript (optional)."""
    body = ""
    for it in items:
        ep = f"<itunes:episode>{it['episode']}</itunes:episode>" if it.get("episode") else ""
        tr = f'<podcast:transcript url="{it["transcript"]}" type="text/vtt"/>' if it.get("transcript") else ""
        body += (
            f"<item><title><![CDATA[{it['title']}]]></title><guid>{it['guid']}</guid>"
            f"<enclosure url=\"{it['url']}\" length=\"1\" type=\"audio/mpeg\"/>{ep}{tr}</item>"
        )
    return (
        f'<?xml version="1.0"?><rss xmlns:itunes="{ITUNES}" xmlns:podcast="{PODCAST_NS}" version="2.0">'
        f"<channel><title>SIB</title>{body}</channel></rss>"
    )


def anchor_items(n: int, *, newest: int | None = None, guest: str = "Jenny White") -> list[dict]:
    """n old items (episode numbers 1001.., newest first); optionally the new episode on top."""
    items = [
        {"title": f"Old show {i}", "guid": f"guid-old-{i}", "episode": str(1000 + i),
         "url": f"https://anchor.fm/s/554c0a2c/podcast/play/{i}/https%3A%2F%2Fcdn%2F{i}.mp3"}
        for i in range(n, 0, -1)
    ]
    if newest is not None:
        items.insert(0, {
            "title": f"Selling to Humans — {guest}", "guid": f"guid-{newest}", "episode": str(newest),
            "url": f"https://anchor.fm/s/554c0a2c/podcast/play/{newest}/https%3A%2F%2Fcdn%2F{newest}.mp3",
        })
    return items


def podtrac(items: list[dict]) -> list[dict]:
    """What the XSL does: only the enclosure URL changes."""
    return [
        {**it, "url": "https://dts.podtrac.com/redirect.m4a/" + it["url"][len("https://"):]}
        for it in items
    ]


class FakeIO:
    """Scripted I/O. `urls` maps URL prefix -> (status, body) or a callable.

    `run_results` maps a substring of the joined argv -> RunResult. A command that
    matches nothing fails (rc 127) unless its program is in `allowed`, so a test
    cannot pass because an unscripted git/aws/ffprobe call silently "succeeded".
    """

    def __init__(self, tmp_path: Path, episode: int = 46) -> None:
        self.clock = Clock()
        self.urls: dict[str, object] = {}
        self.run_results: dict[str, RunResult] = {}
        # Signed in to YouTube Studio by default; a test of the login gate replaces this with 75 or 76.
        self.run_results["youtube_studio check-login"] = RunResult(0, "", "")
        self.ran: list[list[str]] = []
        self.spawned: list[list[str]] = []
        self.spawn_env: list[dict[str, str]] = []
        self.pid_of: dict[str, int] = {}
        self.allowed: set[str] = set()
        self.alive: set[int] = set()
        self.repo = tmp_path / "repo"
        self.repo.mkdir(exist_ok=True)
        self.log_dir = tmp_path / "logs"
        self.ctx = Context(
            episode=episode, repo=self.repo, log_dir=self.log_dir, now=self.clock,
            http_get=self._get, run=self._run, spawn=self._spawn,
            pid_alive=lambda pid: pid in self.alive, grants_dir=tmp_path / "grants",
        )

    def _get(self, url: str) -> tuple[int, str]:
        for prefix, resp in self.urls.items():
            if url.startswith(prefix):
                return resp() if callable(resp) else resp
        return (599, "")

    def _run(self, argv: list[str]) -> RunResult:
        self.ran.append(argv)
        joined = " ".join(argv)
        for needle, res in self.run_results.items():
            if needle in joined:
                return res() if callable(res) else res
        if argv[0] in self.allowed:
            return RunResult(0, "", "")
        return RunResult(127, "", f"FakeIO: unscripted command: {joined}")

    def _spawn(self, argv: list[str], log: Path, env: dict[str, str] | None = None) -> int:
        self.spawned.append(argv)
        self.spawn_env.append(dict(env or {}))
        pid = 1000 + len(self.spawned)
        self.alive.add(pid)
        self.pid_of[log.stem] = pid
        return pid

    def finish(self, step: str, rc: int) -> None:
        """Simulate the detached process of `step` exiting with `rc` (other steps keep running)."""
        self.alive.discard(self.pid_of.get(step))
        self.log_dir.mkdir(parents=True, exist_ok=True)
        (self.log_dir / f"{step}.rc").write_text(f"{rc}\n")


META = {
    "schema_version": 1,
    "episode": {
        "number": 46, "posting_date": "2026-12-08", "recorded_on": "2026-11-20", "duration": "1:00:08",
        "hugo_title": "Episode 46 | Jenny White | CRO at Televerde",
        "tagline": "Sell like a human", "tagline_highlight": "human",
        "guest": {"slug": "jennywhite", "full_name": "Jenny White", "full_title": "CRO at Televerde",
                  "short_title": "CRO at Televerde", "company": "Televerde",
                  "linkedin": "https://www.linkedin.com/in/jenny-whitetv/",
                  "headshot_original": "hugosite/static/img/guest/jennywhite.png",
                  "bio": 'Jenny White runs revenue at Televerde and says "sell like a human" a lot.'},
        "hosts": ["Chad Tindel", "Steve Mayzak"],
        "links": {"youtube_full": "", "spotify": ""},
        "long_description": "First paragraph about Jenny.\n\nSecond paragraph.",
        "links_mentioned": ["https://televerde.com"],
        "topics": ["AI", "Sales"],
        "show_notes": [{"heading": "", "urls": ["https://televerde.com"]}],
    },
    "clips": [],
    "templates": {"episode_long": "{guest_name}: {episode_youtube_full} {episode_spotify} {footer}",
                  "episode_twitter": "{guest_name} {episode_spotify}", "footer": "Subscribe."},
}


def write_meta(io: "FakeIO", meta: dict | None = None) -> Path:
    import copy

    import yaml
    p = io.repo / "episodes" / "Episode46" / "SIB_E46_metadata.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(copy.deepcopy(meta or META), sort_keys=False))
    return p


def add_media(io: "FakeIO") -> str:
    """The files a finished thumbnails step leaves (in the gitignored generated folder), and the master video; returns the video path."""
    d = io.repo / "design" / "generated" / "Episode46"
    for rel in ("d2/thumbnail-youtube-1920x1080-blue.png", "d2/podcast-cover-3000x3000-blue.png",
                "w1/podcast-cover-3000x3000.png", "w1/profilepic-instagram-320x320.png"):
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b"png " + rel.encode())
    video = io.repo.parent / "masters" / "SIB_Episode46_Final.mp4"  # outside the repo, like the real master
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"video bytes")
    return str(video)


def isolate_asset_sync(io: "FakeIO", monkeypatch, tmp_path: Path):
    """The real asset sync aimed at the test repo, a test archive and a FakeDrive. Nothing outside tmp_path is read
    or written: without this, the sync would scan the real design/generated folder."""
    from scripts.podcast_lib import asset_sync
    from tests.test_asset_sync_drive import ROOT, FakeDrive
    monkeypatch.setattr(asset_sync, "REPO_ROOT", io.repo)
    monkeypatch.setenv(asset_sync.LOCAL_ROOT_ENV, str(tmp_path / "archive"))
    monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, ROOT)
    drive = FakeDrive()
    monkeypatch.setattr(asset_sync, "_gws_runner", drive)
    return drive


def new_state(io: "FakeIO", done: tuple[str, ...] = (), media: bool | None = None, **facts):
    """`media` (default: whenever thumbnails or the YouTube wait is done) also makes the files those steps leave."""
    from scripts.podcast_lib.release.state import ReleaseState, state_path
    from scripts.podcast_lib.release.steps import build_steps
    if media is None:
        media = "thumbnails" in done or "youtube_wait_public" in done
    if media:
        facts.setdefault("master_video", add_media(io))
        facts.setdefault("episode_folder", str(Path(facts["master_video"]).parent))  # intake sets both
    state = ReleaseState.new(state_path(46, io.repo), 46, [s.name for s in build_steps()], T0,
                             grants_dir=io.ctx.grants_dir)
    state.facts.update({"baseline_item_count": 47,
                        "baseline_guids": [f"guid-old-{i}" for i in range(1, 48)], **facts})
    for name in done:
        state.transition(name, "done", T0)
    state.save()
    return state
