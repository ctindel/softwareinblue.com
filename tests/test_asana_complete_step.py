"""asana_tracking complete-step: a non-URL release subtask is completed only after its gates are complete in Asana and
the tool itself has checked the step (git on origin/main, the live site, the feeds). No network: git and HTTP are fakes.
"""
from __future__ import annotations

import contextlib
import io
import subprocess
from pathlib import Path

import pytest

from scripts.podcast_lib import asana_step_checks as sc
from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib.asana_client import AsanaClient
from tests.asana_fakes import FakeAsana
from tests.test_asana_tracking import RELEASE_ORDER, TOKEN, TODAY, va_values, write_episode

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
META = """schema_version: 1
episode:
  number: 46
  guest:
    slug: jennywhite
    full_name: Jenny White
  hugo_title: Episode 46 | Jenny White | Strategic Account Director
  links:
    youtube_full: https://youtu.be/JlMeidrCi0s
"""
PAGE = '+++\naliases = ["/46"]\nepisode = "46"\nguests = ["jennywhite"]\nyoutube = "JlMeidrCi0s"\n+++\nBody\n'
ANCHOR_ITEM = ("<item><title><![CDATA[Episode 46 | Jenny White | Strategic Account Director]]></title>"
               "<enclosure url=\"https://anchor.fm/s/554c0a2c/podcast/play/1/x.mp3\" length=\"1\" type=\"audio/mpeg\"/>"
               "<itunes:episode>46</itunes:episode></item>")
PODTRAC_ITEM = ANCHOR_ITEM.replace("https://anchor.fm/", "https://dts.podtrac.com/redirect.m4a/anchor.fm/")
OLD_ITEM = "<item><title>Episode 45 | Someone</title><itunes:episode>45</itunes:episode></item>"
# the theme's markup on the live Episode 46 page
LIVE_EMBED = (b'<div class="embed-responsive embed-responsive-16by9">\n  <iframe class="embed-responsive-item" '
              b'src="//www.youtube.com/embed/JlMeidrCi0s" allowfullscreen></iframe>\n</div>')
ALIAS = ('<html><head><link rel="canonical" href="https://softwareinblue.com/episode46/">'
         '<meta http-equiv="refresh" content="0; url=https://softwareinblue.com/episode46/"></head></html>')


def rss(*items: str) -> bytes:
    return ('<?xml version="1.0"?><rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
            + "".join(items) + "</channel></rss>").encode()


class FakeSources:
    """origin/main files, last-commit shas and HTTP responses."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {
            "episodes/Episode46/SIB_E46_metadata.yaml": META.encode(),
            "episodes/Episode46/LINKEDIN-POST-TEXT.md": b"## Post text\n",
            "hugosite/content/guest/jennywhite.md": b"+++\n+++\n",
            "hugosite/static/img/guest/jennywhite.jpg": JPEG,
            "hugosite/content/episode/episode46.md": PAGE.encode(),
            "hugosite/content/episode/episode45.md": b'+++\nguests = ["someoneelse"]\n+++\n',
        }
        self.http: dict[str, tuple[int, str, bytes]] = {
            sc.ANCHOR_RSS_URL: (200, sc.ANCHOR_RSS_URL, rss(ANCHOR_ITEM, OLD_ITEM)),
            sc.PODTRAC_FEED_URL: (200, sc.PODTRAC_FEED_URL, rss(PODTRAC_ITEM, OLD_ITEM)),
            "https://softwareinblue.com/episode46/": (200, "https://www.softwareinblue.com/episode46/",
                                                      LIVE_EMBED),
            "https://softwareinblue.com/46/": (200, "https://www.softwareinblue.com/46/", ALIAS.encode()),
        }
        self.fetched: list[str] = []
        self.local = self            # working tree view; a test can split it from origin/main

    def show(self, path: str):
        return self.files.get(path)

    def ls(self, directory: str) -> list[str]:
        prefix = directory.rstrip("/") + "/"
        return sorted(p for p in self.files if p.startswith(prefix))

    def last_commit(self, path: str):
        return "a" * 40 if path in self.files else None

    def http_get(self, url: str):
        self.fetched.append(url)
        if url not in self.http:
            raise sc.CheckFailed(f"no response for {url}")
        return self.http[url]


@pytest.fixture
def src() -> FakeSources:
    return FakeSources()


@pytest.fixture
def fake() -> FakeAsana:
    return FakeAsana()


@pytest.fixture
def episodes(tmp_path: Path) -> Path:
    return write_episode(tmp_path / "episodes")


def run(argv, fake, episodes, tmp_path, src, *, apply=False):
    client = AsanaClient(TOKEN, writes_enabled=apply, transport=fake.transport(),
                         log_path=tmp_path / "sib-asana" / "writes.jsonl", sleep=lambda s: None)
    if argv[0] in ("plan", "apply"):
        argv = [*argv, "--episode", "42", "--clips", "11-20", "--start", "2026-12-14", "--skip-from", "2026-12-17",
                "--skip-to", "2026-12-31", "--release-episode", "46"]
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = at.main(argv, client=client, va_values=va_values(), episodes_dir=episodes, today=TODAY, out=out,
                       sources=src)
    return code, out.getvalue(), err.getvalue()


def task(fake, key):
    return next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)


def complete(fake, *slugs):
    for s in slugs:
        task(fake, f"ep46/release/{s}")["completed"] = True


@pytest.fixture
def released(fake, episodes, tmp_path, src):
    assert run(["apply", "--apply"], fake, episodes, tmp_path, src, apply=True)[0] == 0
    return fake


def step(slug, fake, episodes, tmp_path, src, *extra, apply=True):
    return run(["complete-step", "--key", f"ep46/release/{slug}", *extra, *(["--apply"] if apply else [])],
               fake, episodes, tmp_path, src, apply=apply)


# ---- each check passes on the good state and writes Evidence ---------------------------------------------------

PREDECESSORS = {s: RELEASE_ORDER[:i] for i, s in enumerate(RELEASE_ORDER)}


@pytest.mark.parametrize("slug,needle", [
    ("anchor-feed", "itunes:episode 46"),
    ("guest-page", "new guest"),
    ("episode-page", "JlMeidrCi0s"),
    ("site-deploy", "a" * 40),
    ("amplify-build", "https://www.softwareinblue.com/episode46/"),
    ("podtrac-feed", "dts.podtrac.com"),
])
def test_a_passing_check_writes_evidence_and_completes(slug, needle, released, episodes, tmp_path, src):
    """Why: the owner wants the skill, not a person, to tick release steps, and only on evidence it checked itself."""
    complete(released, *PREDECESSORS[slug])
    code, out, err = step(slug, released, episodes, tmp_path, src)
    assert code == 0, err
    t = task(released, f"ep46/release/{slug}")
    assert t["completed"]
    evidence = [ln for ln in t["notes"].splitlines() if ln.startswith("Evidence: ")]
    assert len(evidence) == 1 and needle in evidence[0]


def test_linkedin_text_needs_the_file_and_explicit_owner_approval(released, episodes, tmp_path, src):
    """Why: owner approval cannot be machine-checked; the flag is the recorded statement that it happened."""
    complete(released, *PREDECESSORS["linkedin-text"])
    code, _, err = step("linkedin-text", released, episodes, tmp_path, src)
    assert code == 1 and "--approved-by owner" in err
    code, _, err = step("linkedin-text", released, episodes, tmp_path, src, "--approved-by", "maggie")
    assert code == 1 and "--approved-by owner" in err
    del src.files["episodes/Episode46/LINKEDIN-POST-TEXT.md"]
    code, _, err = step("linkedin-text", released, episodes, tmp_path, src, "--approved-by", "owner")
    assert code == 1 and "LINKEDIN-POST-TEXT.md" in err
    src.files["episodes/Episode46/LINKEDIN-POST-TEXT.md"] = b"x"
    code, _, err = step("linkedin-text", released, episodes, tmp_path, src, "--approved-by", "owner")
    assert code == 0, err
    t = task(released, "ep46/release/linkedin-text")
    assert t["completed"] and "Evidence: " in t["notes"] and "approved by owner" in t["notes"]


# ---- failing checks write nothing ------------------------------------------------------------------------------

def _nothing_written(fake, slug):
    t = task(fake, f"ep46/release/{slug}")
    assert not t["completed"] and "Evidence:" not in t["notes"]


@pytest.mark.parametrize("slug,breakage,message", [
    ("anchor-feed", lambda s: s.http.__setitem__(sc.ANCHOR_RSS_URL, (200, sc.ANCHOR_RSS_URL, rss(OLD_ITEM))),
     "no item for episode 46"),
    ("anchor-feed", lambda s: s.http.__setitem__(sc.ANCHOR_RSS_URL, (503, sc.ANCHOR_RSS_URL, b"")), "HTTP 503"),
    ("guest-page", lambda s: s.files.__setitem__("hugosite/static/img/guest/jennywhite.jpg", PNG), "not a JPEG"),
    ("guest-page", lambda s: s.files.pop("hugosite/static/img/guest/jennywhite.jpg"), "jennywhite.jpg"),
    ("guest-page", lambda s: s.files.pop("hugosite/content/guest/jennywhite.md"), "jennywhite.md"),
    ("episode-page", lambda s: s.files.__setitem__("hugosite/content/episode/episode46.md",
                                                   PAGE.replace("JlMeidrCi0s", "WRONGID0000").encode()),
     "JlMeidrCi0s"),
    ("episode-page", lambda s: s.files.pop("hugosite/content/episode/episode46.md"), "episode46.md"),
    ("site-deploy", lambda s: s.files.pop("hugosite/content/episode/episode46.md"), "episode46.md"),
    ("amplify-build", lambda s: s.http.__setitem__("https://softwareinblue.com/episode46/",
                                                   (200, "https://softwareinblue.com/episode46/", b"old page")),
     "JlMeidrCi0s"),
    ("amplify-build", lambda s: s.http.__setitem__("https://softwareinblue.com/46/",
                                                   (404, "https://softwareinblue.com/46/", b"")), "/46/"),
    ("podtrac-feed", lambda s: s.http.__setitem__(sc.PODTRAC_FEED_URL, (200, sc.PODTRAC_FEED_URL,
                                                                        rss(ANCHOR_ITEM))), "dts.podtrac.com"),
    ("podtrac-feed", lambda s: s.http.__setitem__(sc.PODTRAC_FEED_URL, (200, sc.PODTRAC_FEED_URL, rss(OLD_ITEM))),
     "no item for episode 46"),
])
def test_a_failing_check_is_refused_and_writes_nothing(slug, breakage, message, released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS[slug])
    breakage(src)
    code, _, err = step(slug, released, episodes, tmp_path, src)
    assert code == 1 and "check failed" in err and message in err, err
    _nothing_written(released, slug)


def test_returning_guest_passes_without_a_new_photo(released, episodes, tmp_path, src):
    """Why: a returning guest's page predates this episode; step 4 closes with evidence instead of new work."""
    complete(released, *PREDECESSORS["guest-page"])
    src.files["hugosite/content/episode/episode40.md"] = b'+++\nguests = ["jennywhite", "x"]\n+++\n'
    src.files.pop("hugosite/static/img/guest/jennywhite.jpg")
    code, _, err = step("guest-page", released, episodes, tmp_path, src)
    assert code == 0, err
    assert "Evidence: returning guest (also on episode 40)" in task(released, "ep46/release/guest-page")["notes"]


def test_anchor_item_is_found_by_title_when_there_is_no_episode_tag(released, episodes, tmp_path, src):
    item = ANCHOR_ITEM.replace("<itunes:episode>46</itunes:episode>", "")
    src.http[sc.ANCHOR_RSS_URL] = (200, sc.ANCHOR_RSS_URL, rss(item))
    complete(released, *PREDECESSORS["anchor-feed"])
    assert step("anchor-feed", released, episodes, tmp_path, src)[0] == 0
    # "Episode 4" must not match Episode 46, nor "Episode 460"
    assert sc.find_item(rss("<item><title>Episode 460 | X</title></item>").decode(), 46) is None


def test_anchor_check_polls_the_plain_url_amplify_reads(released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS["anchor-feed"])
    step("anchor-feed", released, episodes, tmp_path, src)
    assert src.fetched == [at.ANCHOR_RSS_URL] and sc.ANCHOR_RSS_URL == at.ANCHOR_RSS_URL


# ---- gates, refusals, dry run ----------------------------------------------------------------------------------

def test_open_gates_refuse_before_any_check_runs(released, episodes, tmp_path, src):
    """Why: a step done out of order (e.g. a push before YouTube is public) must not be ticked even if it looks done."""
    code, _, err = step("site-deploy", released, episodes, tmp_path, src)
    assert code == 1 and "ep46/release/youtube-public" in err and "ep46/release/guest-page" in err
    assert src.fetched == []
    _nothing_written(released, "site-deploy")


@pytest.mark.parametrize("key,message", [
    ("ep46/release/youtube-public", "record-url"),
    ("ep46/release/linkedin-post", "record-url"),
    ("ep46/release/verify", "verify"),
    ("ep42/clip11/drive", "release"),
    ("ep42/clip11", "release"),
    ("ep46/release", "release"),
])
def test_url_verify_clip_and_parent_keys_are_refused(key, message, released, episodes, tmp_path, src):
    code, _, err = run(["complete-step", "--key", key, "--apply"], released, episodes, tmp_path, src, apply=True)
    assert code == 1 and message in err


def test_dry_run_checks_but_writes_nothing(released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS["anchor-feed"])
    before = len(released.writes())
    code, out, _ = step("anchor-feed", released, episodes, tmp_path, src, apply=False)
    assert code == 0 and "DRY RUN" in out and "Evidence: " in out
    assert len(released.writes()) == before
    _nothing_written(released, "anchor-feed")


def test_an_already_complete_step_is_a_no_op_without_checks(released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS["anchor-feed"], "anchor-feed")
    code, out, _ = step("anchor-feed", released, episodes, tmp_path, src)
    assert code == 0 and "already complete" in out and src.fetched == []


def test_a_frozen_release_parent_is_refused(released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS["anchor-feed"])
    parent = task(released, "ep46/release")
    parent["completed"] = True
    code, _, err = step("anchor-feed", released, episodes, tmp_path, src)
    assert code == 1 and "completed" in err
    _nothing_written(released, "anchor-feed")


def test_apply_keeps_an_evidence_line(released, episodes, tmp_path, src):
    """Why: if someone reopens a ticked step, a later apply must not erase the evidence it was ticked on."""
    complete(released, *PREDECESSORS["anchor-feed"])
    step("anchor-feed", released, episodes, tmp_path, src)
    t = task(released, "ep46/release/anchor-feed")
    t["completed"] = False
    t["name"] = "stale"
    assert run(["apply", "--apply"], released, episodes, tmp_path, src, apply=True)[0] == 0
    assert "Evidence: " in t["notes"]


# ---- legacy subtasks -------------------------------------------------------------------------------------------

def _add_legacy(fake, slug, parent_key="ep46/release"):
    parent = task(fake, parent_key)
    sib = next(t for t in fake.tasks.values() if t["parent"] == parent["gid"])
    gid = f"77{len(fake.tasks)}"
    fake.tasks[gid] = {**sib, "gid": gid, "name": f"old {slug}", "completed": False,
                       "notes": f"[sib-key: {parent_key}/{slug}]"}
    return fake.tasks[gid]


def test_legacy_subtask_is_closed_as_superseded(released, episodes, tmp_path, src):
    t = _add_legacy(released, "transcribe")
    code, _, err = run(["complete-step", "--key", "ep46/release/transcribe", "--apply"],
                       released, episodes, tmp_path, src, apply=True)
    assert code == 1 and "--legacy-obsolete" in err and not t["completed"]
    code, _, err = run(["complete-step", "--key", "ep46/release/transcribe", "--legacy-obsolete", "--apply"],
                       released, episodes, tmp_path, src, apply=True)
    assert code == 0, err
    assert t["completed"] and "Evidence: superseded by the 11-step release order" in t["notes"]
    assert src.fetched == []


@pytest.mark.parametrize("key", ["ep46/release/anchor-feed", "ep42/clip11/drive", "ep42/clip11/yt-h"])
def test_legacy_obsolete_is_refused_for_current_steps_and_clip_tasks(key, released, episodes, tmp_path, src):
    code, _, err = run(["complete-step", "--key", key, "--legacy-obsolete", "--apply"],
                       released, episodes, tmp_path, src, apply=True)
    assert code == 1
    assert not task(released, key)["completed"]


# ---- the real git source reads origin/main, not the working tree -----------------------------------------------

@pytest.mark.real_process
def test_git_sources_read_origin_main_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)  # noqa: E731
    g("init", "-q")
    g("config", "user.email", "t@example.invalid")
    g("config", "user.name", "t")
    (repo / "hugosite/content/episode").mkdir(parents=True)
    (repo / "hugosite/content/episode/episode46.md").write_text(PAGE)
    g("add", "-A")
    g("commit", "-q", "-m", "page")
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    g("update-ref", "refs/remotes/origin/main", sha)
    (repo / "hugosite/content/episode/episode47.md").write_text("local only")
    s = sc.GitSources(repo, fetch=False)
    assert s.show("hugosite/content/episode/episode46.md") == PAGE.encode()
    assert s.show("hugosite/content/episode/episode47.md") is None
    assert s.ls("hugosite/content/episode") == ["hugosite/content/episode/episode46.md"]
    assert s.last_commit("hugosite/content/episode/episode46.md") == sha
    assert s.last_commit("hugosite/content/episode/episode47.md") is None


# ---- working tree before the push, origin/main after it --------------------------------------------------------

def _split(src: FakeSources) -> FakeSources:
    """A working tree that has the episode's files while origin/main does not have them yet."""
    local = FakeSources()
    for p in ("hugosite/content/episode/episode46.md", "hugosite/content/guest/jennywhite.md",
              "hugosite/static/img/guest/jennywhite.jpg"):
        src.files.pop(p)
    src.local = local
    return local


def test_guest_and_episode_page_are_checked_in_the_working_tree_before_the_push(released, episodes, tmp_path, src):
    """Why: site-deploy requires steps 4 and 5, so they must be tickable before anything is on origin/main."""
    _split(src)
    complete(released, *PREDECESSORS["guest-page"])
    assert step("guest-page", released, episodes, tmp_path, src)[0] == 0
    assert step("episode-page", released, episodes, tmp_path, src)[0] == 0
    assert "in the working tree" in task(released, "ep46/release/episode-page")["notes"]
    code, _, err = step("site-deploy", released, episodes, tmp_path, src)
    assert code == 1 and "not in origin/main" in err


def test_site_deploy_rechecks_youtube_id_and_guest_files_on_origin_main(released, episodes, tmp_path, src):
    """Why: a push of a stale page (old YouTube id) or without the guest photo must not be ticked as deployed."""
    complete(released, *PREDECESSORS["site-deploy"])
    src.files["hugosite/content/episode/episode46.md"] = PAGE.replace("JlMeidrCi0s", "WRONGID0000").encode()
    code, _, err = step("site-deploy", released, episodes, tmp_path, src)
    assert code == 1 and "JlMeidrCi0s" in err
    src.files["hugosite/content/episode/episode46.md"] = PAGE.encode()
    src.files.pop("hugosite/static/img/guest/jennywhite.jpg")
    code, _, err = step("site-deploy", released, episodes, tmp_path, src)
    assert code == 1 and "jennywhite.jpg" in err
    _nothing_written(released, "site-deploy")


def test_worktree_sources_read_files_and_refuse_paths_outside_the_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "hugosite/content/episode").mkdir(parents=True)
    (repo / "hugosite/content/episode/episode46.md").write_text(PAGE)
    w = sc.WorkTreeSources(repo)
    assert w.show("hugosite/content/episode/episode46.md") == PAGE.encode()
    assert w.show("hugosite/content/episode/episode47.md") is None
    assert w.ls("hugosite/content/episode") == ["hugosite/content/episode/episode46.md"]
    with pytest.raises(sc.CheckFailed, match="outside"):
        w.show("../secret")



# ---- review round 1 (PR 36) -------------------------------------------------------------------------------------

@pytest.mark.real_process
def test_a_failed_fetch_refuses_instead_of_checking_a_stale_origin_main(tmp_path):
    """F-1. Why: a stale origin/main could tick a push that never reached main, or miss one that did."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(tmp_path / "missing.git")], check=True)
    with pytest.raises(sc.CheckFailed, match="git fetch origin main failed"):
        sc.GitSources(repo)


def test_a_sources_failure_is_a_refusal_that_writes_nothing(released, episodes, tmp_path, src, monkeypatch):
    complete(released, *PREDECESSORS["site-deploy"])

    def broken(*a, **k):
        raise sc.CheckFailed("git fetch origin main failed: fatal: could not read from remote")
    monkeypatch.setattr(sc, "GitSources", broken)
    code, _, err = run(["complete-step", "--key", "ep46/release/site-deploy", "--apply"], released, episodes,
                       tmp_path, None, apply=True)
    assert code == 1 and "git fetch origin main failed" in err
    _nothing_written(released, "site-deploy")


@pytest.mark.parametrize("page", [
    PAGE.replace('aliases = ["/46"]', 'aliases = ["/460"]\nDescription = "see \\"/46\\""'),
    PAGE.replace('aliases = ["/46"]', 'aliases = []\n# aliases = ["/46"]'),
    PAGE.replace('youtube = "JlMeidrCi0s"', 'youtube = "OTHERID0000"\nDescription = "youtube = \\"JlMeidrCi0s\\""'),
])
def test_episode_page_reads_aliases_and_youtube_from_the_front_matter(page, released, episodes, tmp_path, src):
    """F-3. Why: a substring match passes on a description or a comment that merely mentions /46 or the id."""
    complete(released, *PREDECESSORS["episode-page"])
    src.files["hugosite/content/episode/episode46.md"] = page.encode()
    code, _, err = step("episode-page", released, episodes, tmp_path, src)
    assert code == 1 and "check failed" in err, err


def test_episode_page_accepts_a_trailing_slash_alias(released, episodes, tmp_path, src):
    complete(released, *PREDECESSORS["episode-page"])
    src.files["hugosite/content/episode/episode46.md"] = PAGE.replace('"/46"', '"/46/"').encode()
    assert step("episode-page", released, episodes, tmp_path, src)[0] == 0


def test_live_page_must_embed_the_video_not_just_mention_its_id(released, episodes, tmp_path, src):
    """F-4. Why: an old build linking the video in text, or a page whose player embeds another id, is not deployed."""
    complete(released, *PREDECESSORS["amplify-build"])
    url = "https://softwareinblue.com/episode46/"
    src.http[url] = (200, "https://www.softwareinblue.com/episode46/",
                     b'<a href="https://youtu.be/JlMeidrCi0s">watch</a>'
                     b'<iframe src="//www.youtube.com/embed/OTHERID0000"></iframe>')
    code, _, err = step("amplify-build", released, episodes, tmp_path, src)
    assert code == 1 and "embed" in err
    _nothing_written(released, "amplify-build")


@pytest.mark.parametrize("where,value", [
    ("refresh", "https://evil.example/episode46/"),
    ("refresh", "https://softwareinblue.com.evil.example/episode46/"),
    ("final", "https://evil.example/episode46/"),
    ("refresh", "https://softwareinblue.com/episode460/"),
])
def test_alias_must_land_on_the_site_episode_page(where, value, released, episodes, tmp_path, src):
    """F-5. Why: a redirect to another host or another episode is not the alias the owner checks."""
    complete(released, *PREDECESSORS["amplify-build"])
    alias = "https://softwareinblue.com/46/"
    if where == "refresh":
        src.http[alias] = (200, "https://www.softwareinblue.com/46/", ALIAS.replace(
            "https://softwareinblue.com/episode46/", value).encode())
    else:
        src.http[alias] = (200, value, b"")
    code, _, err = step("amplify-build", released, episodes, tmp_path, src)
    assert code == 1 and "/46/" in err, err


# ---- review round 2 (PR 36) -------------------------------------------------------------------------------------

def test_episode_page_that_ends_on_another_host_is_refused(released, episodes, tmp_path, src):
    """F-7. Why: a redirect to a mirror or a parked domain with a copy of the embed is not the deployed site."""
    complete(released, *PREDECESSORS["amplify-build"])
    src.http["https://softwareinblue.com/episode46/"] = (200, "https://evil.example/episode46/", LIVE_EMBED)
    code, _, err = step("amplify-build", released, episodes, tmp_path, src)
    assert code == 1 and "not the site's /episode46/ page" in err, err
    _nothing_written(released, "amplify-build")
