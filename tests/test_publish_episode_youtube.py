"""`publish-episode-youtube`: dry run by default, --upload gating, the id is written only after verification.

Everything outside the repo is faked: the browser (youtube_studio._launch raises if reached), the upload
(youtube_studio.upload_video is replaced), oEmbed (wait_public is replaced). No network, no browser.
"""
from __future__ import annotations

import urllib.error
import secrets
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import typer
import yaml
from typer.testing import CliRunner

from scripts.podcast_lib import human_gate, outbound
from scripts.podcast_lib import youtube_studio as ys
from tests.thumbs import png_bytes
from scripts.podcast_lib.commands import publish_episode_youtube as pub
from scripts.podcast_lib.release.grants import GrantStore

runner = CliRunner()
app = typer.Typer()
app.command()(pub.run)

ID = "AAAAAAAAAAA"
PAGE = '+++\ntitle = "Episode 46 | Jenny White"\nyoutube = ""\n+++\n'
META = {
    "episode": {
        "number": 46,
        "hugo_title": "Episode 46 | Jenny White",
        "long_description": "Word one.\n\nWord two.",
        "topics": ["sales"],
        "links": {},
    },
    "chapters": [{"timestamp": "0:00", "title": "Intro"}],
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    ep = root / "episodes" / "Episode46"
    ep.mkdir(parents=True)
    (ep / "SIB_E46_metadata.yaml").write_text(yaml.safe_dump(META, sort_keys=False))
    (ep / "Episode46_Final.mp4").write_bytes(b"v" * 10)
    page = root / "hugosite" / "content" / "episode" / "episode46.md"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE)
    (root / "thumb.png").write_bytes(png_bytes(1280, 720, total=100))

    monkeypatch.setattr(pub, "REPO_ROOT", root)
    monkeypatch.setattr(ys, "REPO_ROOT", root)
    monkeypatch.setattr(ys, "PROFILE_DIR", tmp_path / "cfg" / "profile")
    monkeypatch.setattr(ys, "SNAPSHOT_ROOT", tmp_path / "cfg" / "snapshots")
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL", raising=False)
    monkeypatch.delenv("SIB_RELEASE_CHILD", raising=False)
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.delenv("SIB_VIDEO_ROOT", raising=False)

    def no_browser(*a, **kw):
        raise AssertionError("a browser was opened")
    monkeypatch.setattr(ys, "_launch", no_browser)

    def no_oembed(video_id, **kw):
        raise AssertionError("oEmbed was asked")
    monkeypatch.setattr(pub, "wait_public", no_oembed)
    return root


@pytest.fixture
def person(monkeypatch):
    """A person at a terminal: the human gate passes. Tests that need no person leave this out."""
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)


def _args(root: Path, *extra: str) -> list[str]:
    return ["46", "--video", str(root / "episodes/Episode46/Episode46_Final.mp4"),
            "--thumbnail", str(root / "thumb.png"), *extra]


def _yaml(root: Path) -> str:
    return (root / "episodes/Episode46/SIB_E46_metadata.yaml").read_text()


def _page(root: Path) -> str:
    return (root / "hugosite/content/episode/episode46.md").read_text()


class Upload:
    """Replaces youtube_studio.upload_video; returns or raises what the test asks for."""

    def __init__(self, result=None, raises=None) -> None:
        self.calls: list[ys.UploadSpec] = []
        self.kwargs: list[dict] = []
        self.result = result if result is not None else ys.UploadResult(video_id=ID)
        self.raises = raises

    def __call__(self, spec, **kw):
        self.calls.append(spec)
        self.kwargs.append(kw)
        if self.raises:
            raise self.raises
        return self.result


def _stub_upload(monkeypatch, upload: Upload) -> Upload:
    monkeypatch.setattr(ys, "upload_video", upload)
    return upload


# ---- dry run is the default -------------------------------------------------------------------

def test_no_flag_is_a_dry_run_that_opens_nothing_and_changes_nothing(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload(raises=AssertionError("uploaded in a dry run")))
    r = runner.invoke(app, _args(repo))
    assert r.exit_code == 0, r.output
    assert up.calls == []
    assert "dry run" in r.output and "nothing was opened or uploaded" in r.output
    assert "Episode 46 | Jenny White" in r.output
    assert "visibility:  private" in r.output  # the default
    assert "(10 bytes)" in r.output and "(100 bytes)" in r.output
    assert _yaml(repo) == yaml.safe_dump(META, sort_keys=False) and _page(repo) == PAGE


def test_the_plan_says_the_tags_are_not_applied(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo))
    assert "NOT applied" in r.output and "sales" in r.output


def test_the_plan_shows_the_publish_instant_in_eastern_and_utc(repo, monkeypatch):
    """Why: a typed 07:00 must be read as 07:00 ET, and the operator must see both clocks to check it."""
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--visibility", "public", "--publish-at", "2026-12-08T07:00"))
    assert r.exit_code == 0, r.output
    assert "2026-12-08 07:00 EST (2026-12-08 12:00 UTC)" in r.output


def test_a_publish_time_with_an_offset_is_shown_in_eastern(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--visibility", "public", "--publish-at", "2026-12-08T12:00+00:00"))
    assert "2026-12-08 07:00 EST" in r.output


def test_the_plan_shows_the_channel_and_the_help_names_the_zone(repo, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "c" * 22)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo))
    assert "channel:     UC" + "c" * 22 in r.output
    h = runner.invoke(app, ["--help"])
    assert "America/New_York" in h.output and "--publish-at" in h.output


def test_upload_and_dry_run_together_are_refused(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--dry-run"))
    assert r.exit_code == 2 and up.calls == []


def test_a_missing_video_is_refused_before_anything_else(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, ["46", "--video", str(repo / "nope.mp4"), "--thumbnail", str(repo / "thumb.png")])
    assert r.exit_code == 2 and "not a file" in r.output and up.calls == []


def test_a_video_outside_episodes_is_refused_with_exit_2(repo, monkeypatch, tmp_path):
    """S-F: the path must be an .mp4 under episodes/."""
    outside = tmp_path / "Episode46_Final.mp4"
    outside.write_bytes(b"x")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, ["46", "--video", str(outside), "--thumbnail", str(repo / "thumb.png"), "--upload"])
    assert r.exit_code == 2 and "must be under" in r.output and up.calls == []


def test_a_bad_channel_setting_is_refused_with_exit_2(repo, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "@softwareinblue")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 2 and "channel id" in r.output and up.calls == []


# ---- --upload gates the real upload -----------------------------------------------------------

def test_a_private_upload_needs_no_person_and_records_the_verified_id(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert len(up.calls) == 1 and up.calls[0].visibility == "private"
    assert f"recorded {ID}" in r.output


def test_a_public_upload_without_a_person_is_refused_by_the_human_gate(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 2 and "interactive terminal" in r.output and up.calls == []


def test_a_scheduled_upload_without_a_person_is_refused_by_the_human_gate(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public", "--publish-at", "2031-01-02T10:00"))
    assert r.exit_code == 2 and up.calls == []


def test_a_public_upload_with_a_person_is_verified_with_oembed(repo, monkeypatch, person):
    up = _stub_upload(monkeypatch, Upload())
    asked: list[str] = []
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: asked.append(vid) or True)
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 0, r.output
    assert asked == [ID] and up.calls[0].visibility == "public"


def test_a_forged_release_child_token_is_refused_for_a_public_upload(repo, monkeypatch):
    """Why (SEC-H1): a 32-hex value that passed a shape check was enough to skip the gate. Only a token the
    engine recorded in the grants store passes; an all-zero value was never issued."""
    monkeypatch.setenv("SIB_RELEASE_CHILD", "0" * 32)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 2 and "interactive terminal" in r.output and up.calls == []


def test_a_recorded_release_child_token_passes_the_gate_once(repo, monkeypatch):
    token = secrets.token_hex(16)
    GrantStore(None, 46).issue_child(outbound.YOUTUBE_PUBLISH_SCOPE, token, datetime.now(timezone.utc))
    monkeypatch.setenv("SIB_RELEASE_CHILD", token)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 0, r.output
    assert len(up.calls) == 1
    assert GrantStore(None, 46).load()["children"] == {}  # spent: the record is gone


def test_a_scheduled_upload_is_verified_in_studio_not_with_oembed(repo, monkeypatch, person):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public", "--publish-at", "2031-01-02T10:00"))
    assert r.exit_code == 0, r.output
    assert up.calls[0].publish_at == datetime(2031, 1, 2, 10, 0, tzinfo=ZoneInfo("America/New_York"))


def test_publish_at_with_a_private_video_is_refused(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--publish-at", "2031-01-02T10:00"))
    assert r.exit_code == 2 and "needs --visibility public" in r.output and up.calls == []


def test_an_episode_that_already_has_a_youtube_link_is_refused_before_any_upload(repo, monkeypatch):
    """W4: a second upload would duplicate the video. Refused with exit 2 and nothing touched."""
    meta = yaml.safe_load(_yaml(repo))
    meta["episode"]["links"] = {"youtube_full": "https://youtu.be/ZZZZZZZZZZZ"}
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 2 and "already" in r.output and up.calls == []


def test_an_episode_page_that_already_has_a_youtube_id_is_refused_before_any_upload(repo, monkeypatch):
    (repo / "hugosite/content/episode/episode46.md").write_text(PAGE.replace('youtube = ""', 'youtube = "ZZZZZZZZZZZ"'))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 2 and "ZZZZZZZZZZZ" in r.output and up.calls == []


# ---- the id is written only after success and verification ------------------------------------

def test_nothing_is_recorded_when_the_upload_fails(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload(raises=ys.StudioError("upload-x", "boom")))
    before_yaml, before_page = _yaml(repo), _page(repo)
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 1 and "nothing recorded" in r.output
    assert _yaml(repo) == before_yaml and _page(repo) == before_page


def test_a_public_video_that_fails_oembed_is_not_recorded_but_its_id_is_printed(repo, monkeypatch, person):
    _stub_upload(monkeypatch, Upload())
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: False)
    before_yaml, before_page = _yaml(repo), _page(repo)
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 1 and "NOT verified" in r.output and ID in r.output
    assert _yaml(repo) == before_yaml and _page(repo) == before_page


def test_a_verified_id_is_written_to_the_yaml_and_the_episode_page(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert f"youtube_full: https://youtu.be/{ID}" in _yaml(repo)
    assert f'youtube = "{ID}"' in _page(repo)


def test_a_conflicting_existing_link_refuses_and_writes_nothing(repo, monkeypatch):
    """Belt and braces: the W4 refusal catches this before upload; record_video also refuses to overwrite."""
    meta = yaml.safe_load(_yaml(repo))
    meta["episode"]["links"] = {"youtube_full": "https://youtu.be/ZZZZZZZZZZZ"}
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    before_yaml, before_page = _yaml(repo), _page(repo)
    with pytest.raises(pub.RecordError, match="not overwriting"):
        pub.record_video(repo, 46, ID)
    assert _yaml(repo) == before_yaml and _page(repo) == before_page


def test_a_page_with_another_id_stops_the_record_before_the_yaml_is_touched(repo):
    (repo / "hugosite/content/episode/episode46.md").write_text(PAGE.replace('youtube = ""', 'youtube = "ZZZZZZZZZZZ"'))
    before_yaml = _yaml(repo)
    with pytest.raises(pub.RecordError, match="not overwriting"):
        pub.record_video(repo, 46, ID)
    assert _yaml(repo) == before_yaml


def test_recording_the_same_id_again_changes_nothing(repo):
    assert pub.record_video(repo, 46, ID)  # first time: YAML and page change
    assert pub.record_video(repo, 46, ID) == []  # second time: already there


def test_without_an_episode_page_only_the_yaml_is_written(repo):
    (repo / "hugosite/content/episode/episode46.md").unlink()
    changed = pub.record_video(repo, 46, ID)
    assert [p.name for p in changed] == ["SIB_E46_metadata.yaml"]


# ---- exit codes the release engine maps ------------------------------------------------------

def test_not_signed_in_exits_75_and_names_the_login_command(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload(raises=ys.NotSignedIn("redirected to sign-in")))
    before_yaml = _yaml(repo)
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 75
    assert "python3 -m scripts.podcast_lib.youtube_studio login" in r.output
    assert _yaml(repo) == before_yaml


def test_a_channel_choice_exits_76(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload(raises=ys.ChannelChoice("set SIB_YOUTUBE_CHANNEL")))
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 76 and "SIB_YOUTUBE_CHANNEL" in r.output


# ---- oEmbed polling and its network failure mode (no network: the call is replaced) ---------

def test_wait_public_polls_until_oembed_answers_200(monkeypatch):
    answers = iter([404, 404, 200])
    sleeps: list[float] = []
    assert pub.wait_public(ID, status=lambda vid: next(answers), sleep=sleeps.append,
                           clock=lambda: 0.0) is True
    assert sleeps == [30, 30]


def test_wait_public_gives_up_at_its_bound(monkeypatch):
    t = {"now": 0.0}

    def tick(seconds):
        t["now"] += seconds
    assert pub.wait_public(ID, timeout_s=60, interval_s=30, status=lambda vid: 404,
                           sleep=tick, clock=lambda: t["now"]) is False


def test_oembed_status_maps_http_and_network_errors(monkeypatch):
    def http_404(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    def offline(req, timeout):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(pub.urllib.request, "urlopen", http_404)
    assert pub._oembed_status(ID) == 404
    monkeypatch.setattr(pub.urllib.request, "urlopen", offline)
    assert pub._oembed_status(ID) == 599


# ---- --video-root: one extra root for a master video that lives outside the repo -----------------

@pytest.fixture
def masters(repo, tmp_path):
    """The real master video lives outside the repo (Episode 46 is in ~/Documents/...), so not under episodes/."""
    d = tmp_path / "masters"
    d.mkdir()
    (d / "SIB_E46_Final.mp4").write_bytes(b"v" * 10)
    return d


def _outside(root: Path, masters: Path, *extra: str) -> list[str]:
    return ["46", "--video", str(masters / "SIB_E46_Final.mp4"), "--thumbnail", str(root / "thumb.png"), *extra]


def test_the_video_root_option_admits_the_master_video_outside_episodes(repo, masters, monkeypatch):
    up = _stub_upload(monkeypatch, Upload(raises=AssertionError("uploaded in a dry run")))
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters)))
    assert r.exit_code == 0, r.output
    assert f"video root:  {masters}" in r.output and up.calls == []


def test_without_the_video_root_the_same_video_is_still_refused(repo, masters, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--upload"))
    assert r.exit_code == 2 and "must be under" in r.output


def test_the_env_root_is_used_when_the_option_is_absent(repo, masters, monkeypatch):
    monkeypatch.setenv("SIB_VIDEO_ROOT", str(masters))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters))
    assert r.exit_code == 0, r.output
    assert f"video root:  {masters}" in r.output


def test_the_option_wins_over_an_env_root_that_would_admit_the_video(repo, masters, monkeypatch, tmp_path):
    """Why: the operator's explicit flag is what the run is approved with; a stale env value must not widen it."""
    monkeypatch.setenv("SIB_VIDEO_ROOT", str(masters))
    other = tmp_path / "other"
    other.mkdir()
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(other)))
    assert r.exit_code == 2 and "must be under" in r.output


def test_the_option_wins_over_an_invalid_env_root(repo, masters, monkeypatch):
    monkeypatch.setenv("SIB_VIDEO_ROOT", "/")
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters)))
    assert r.exit_code == 0, r.output


def test_an_unsafe_video_root_option_is_refused_with_exit_2(repo, masters, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    for bad in ("Documents/x", "/", "/usr/bin"):
        r = runner.invoke(app, _outside(repo, masters, "--video-root", bad, "--upload"))
        assert r.exit_code == 2 and "refused" in r.output and up.calls == [], bad


def test_a_public_upload_through_the_video_root_still_needs_a_person(repo, masters, monkeypatch):
    """Why: the root only widens where the file may come from; the public/scheduled human gate is unchanged."""
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload", "--visibility", "public"))
    assert r.exit_code == 2 and "interactive terminal" in r.output and up.calls == []


def test_a_scheduled_upload_through_the_video_root_still_needs_a_person(repo, masters, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload",
                                    "--visibility", "public", "--publish-at", "2031-01-02T10:00"))
    assert r.exit_code == 2 and "interactive terminal" in r.output and up.calls == []


def test_a_private_upload_through_the_video_root_needs_no_person(repo, masters, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload"))
    assert r.exit_code == 0, r.output
    assert len(up.calls) == 1 and up.calls[0].video == masters / "SIB_E46_Final.mp4"
    assert up.calls[0].video_root == masters


def test_a_public_upload_through_the_video_root_with_a_person_is_verified_and_recorded(repo, masters, monkeypatch, person):
    up = _stub_upload(monkeypatch, Upload())
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload", "--visibility", "public"))
    assert r.exit_code == 0, r.output
    assert f"recorded {ID}" in r.output and up.calls[0].visibility == "public"


def test_a_forged_release_child_token_still_fails_for_a_public_upload_through_the_root(repo, masters, monkeypatch):
    monkeypatch.setenv("SIB_RELEASE_CHILD", "0" * 32)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload", "--visibility", "public"))
    assert r.exit_code == 2 and "interactive terminal" in r.output and up.calls == []


def test_a_recorded_release_child_token_passes_the_gate_once_through_the_root(repo, masters, monkeypatch):
    token = secrets.token_hex(16)
    GrantStore(None, 46).issue_child(outbound.YOUTUBE_PUBLISH_SCOPE, token, datetime.now(timezone.utc))
    monkeypatch.setenv("SIB_RELEASE_CHILD", token)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _outside(repo, masters, "--video-root", str(masters), "--upload", "--visibility", "public"))
    assert r.exit_code == 0, r.output
    assert len(up.calls) == 1 and GrantStore(None, 46).load()["children"] == {}


# ---- --headed: a visible window for the owner; SIB_YOUTUBE_HEADED=1 is the same switch ----------------

RELEASE_TOKEN = "0" * 32


def test_the_upload_is_headless_by_default(repo, monkeypatch):
    monkeypatch.delenv(ys.HEADED_ENV, raising=False)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and up.kwargs[-1]["headed"] is False


def test_headed_option_asks_for_the_visible_window(repo, monkeypatch):
    monkeypatch.delenv(ys.HEADED_ENV, raising=False)
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--headed"))
    assert r.exit_code == 0 and up.kwargs[-1]["headed"] is True


def test_the_environment_switch_alone_asks_for_the_visible_window(repo, monkeypatch):
    monkeypatch.setenv(ys.HEADED_ENV, "1")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and up.kwargs[-1]["headed"] is True


def test_the_option_wins_over_the_environment_switch(repo, monkeypatch):
    monkeypatch.setenv(ys.HEADED_ENV, "0")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--headed"))
    assert r.exit_code == 0 and up.kwargs[-1]["headed"] is True


def test_headed_with_dry_run_is_accepted_and_does_nothing_extra(repo, monkeypatch):
    monkeypatch.setenv(ys.HEADED_ENV, "1")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--headed", "--dry-run"))
    assert r.exit_code == 0 and up.calls == []
    assert "dry run" in r.output and "headed mode" not in r.output


def test_the_release_engine_child_ignores_headed_even_if_asked(repo, monkeypatch):
    """Why: the engine runs unattended. A window must never be asked for by its run, flag or environment."""
    monkeypatch.setenv("SIB_RELEASE_CHILD", RELEASE_TOKEN)
    monkeypatch.setenv(ys.HEADED_ENV, "1")
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--headed"))
    assert r.exit_code == 0 and up.kwargs[-1]["headed"] is False
    assert "ignored for a release-engine run" in r.output


# ---- --resume-video-id: finish an existing draft; no upload, no file, gate for public/scheduled ------------

class Resume:
    """Replaces youtube_studio.resume_draft; records each call and returns or raises what the test asks for."""

    def __init__(self, raises=None) -> None:
        self.calls: list = []
        self.raises = raises

    def __call__(self, spec, **kw):
        self.calls.append((spec, kw))
        if self.raises:
            raise self.raises
        return spec.video_id


def _stub_resume(monkeypatch, resume: Resume) -> Resume:
    monkeypatch.setattr(ys, "resume_draft", resume)
    return resume


def _human(monkeypatch) -> None:
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)


@pytest.fixture
def resume_channel(repo, monkeypatch):  # after `repo`, which clears the variable
    """Resume needs the channel the page must be on. The repo fixture clears it, so each resume test sets it."""
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)


def _resume_args(root: Path, *extra: str) -> list[str]:
    return ["46", "--resume-video-id", ID, "--thumbnail", str(root / "thumb.png"), *extra]




@pytest.mark.parametrize("extra", [
    ["--video", "/x/Episode46_Final.mp4"], ["--upload"], ["--video-root", "/x/y/z"],
], ids=["video", "upload", "video-root"])
@pytest.mark.usefixtures("resume_channel")
def test_resume_refuses_any_option_that_would_upload_a_file(repo, monkeypatch, extra):
    """Why: resume never uploads. Asking for a file or an upload with it is a mistake and is refused."""
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo) + extra)
    assert r.exit_code == 2 and res.calls == []


@pytest.mark.usefixtures("resume_channel")
def test_resume_refuses_a_malformed_id_before_anything_else(repo, monkeypatch):
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, ["46", "--resume-video-id", "../../x"])
    assert r.exit_code == 2 and res.calls == [] and "refused" in r.output


@pytest.mark.usefixtures("resume_channel")
def test_resume_dry_run_prints_the_plan_and_changes_nothing(repo, monkeypatch):
    res = _stub_resume(monkeypatch, Resume())
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo) + ["--dry-run"])
    assert r.exit_code == 0 and res.calls == [] and _yaml(repo) == before
    assert "RESUME existing draft (no upload)" in r.output
    assert ID in r.output and "Episode 46 | Jenny White" in r.output and "thumb.png" in r.output
    assert "visibility:  private" in r.output


@pytest.mark.usefixtures("resume_channel")
def test_resume_dry_run_shows_the_first_300_characters_of_the_description(repo, monkeypatch):
    _stub_resume(monkeypatch, Resume())
    long_text = "x" * 500
    meta = yaml.safe_load(_yaml(repo))
    meta["episode"]["long_description"] = long_text
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    r = runner.invoke(app, _resume_args(repo) + ["--dry-run"])
    assert "x" * 300 in r.output and "x" * 301 not in r.output


@pytest.mark.usefixtures("resume_channel")
def test_resume_private_runs_without_a_gate_and_records_nothing(repo, monkeypatch):
    """Why: the fill-only run is the owner's first step. It publishes nothing and writes no id."""
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)  # no terminal: a private run still goes
    res = _stub_resume(monkeypatch, Resume())
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0 and len(res.calls) == 1
    assert res.calls[0][0].visibility == "private"
    assert _yaml(repo) == before  # nothing recorded for a private run
    assert "nothing recorded" in r.output or "private" in r.output


@pytest.mark.usefixtures("resume_channel")
def test_resume_public_without_the_gate_is_refused_before_any_browser_launch(repo, monkeypatch):
    """Why: the public path is the human gate's. Without a terminal it stops before the browser is opened."""
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo) + ["--visibility", "public"])
    assert r.exit_code == 2 and res.calls == []
    assert "needs an interactive terminal" in r.output or "refused" in r.output


@pytest.mark.usefixtures("resume_channel")
def test_resume_public_at_a_terminal_records_the_id_once_it_is_verified(repo, monkeypatch):
    _human(monkeypatch)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo) + ["--visibility", "public"])
    assert r.exit_code == 0 and len(res.calls) == 1
    assert f"https://youtu.be/{ID}" in _yaml(repo)


@pytest.mark.usefixtures("resume_channel")
def test_resume_public_that_is_not_verified_records_nothing(repo, monkeypatch):
    _human(monkeypatch)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: False)
    _stub_resume(monkeypatch, Resume())
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo) + ["--visibility", "public"])
    assert r.exit_code == 1 and _yaml(repo) == before


@pytest.mark.usefixtures("resume_channel")
def test_a_failed_resume_says_nothing_was_recorded(repo, monkeypatch):
    _stub_resume(monkeypatch, Resume(raises=ys.StudioError("resume-readback", "title differs")))
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 1 and "nothing recorded" in r.output and _yaml(repo) == before


@pytest.mark.usefixtures("resume_channel")
def test_resume_is_refused_for_the_release_engine_child(repo, monkeypatch):
    monkeypatch.setenv("SIB_RELEASE_CHILD", "0" * 32)
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 2 and res.calls == []


# ---- PR 15 round 1: headed resolution (F-3/F-11/F-14), the gate for every non-private run (F-2), the record rule
# (F-12), and the already-recorded refusal (F-5) ----------------------------------------------------------------

@pytest.mark.usefixtures("resume_channel")
@pytest.mark.parametrize("env, flag, expected", [
    (None, False, False), ("1", False, True), ("0", True, True), ("0", False, False), ("true", False, False),
], ids=["default", "env-1", "option-wins", "env-0", "env-other"])
def test_resume_resolves_headed_exactly_like_upload(repo, monkeypatch, env, flag, expected):
    """Why (F-3, F-11, F-14): the owner's documented switch must work for resume, and the option wins over it."""
    if env is None:
        monkeypatch.delenv(ys.HEADED_ENV, raising=False)
    else:
        monkeypatch.setenv(ys.HEADED_ENV, env)
    res = _stub_resume(monkeypatch, Resume())
    args = _resume_args(repo, "--headed") if flag else _resume_args(repo)
    r = runner.invoke(app, args)
    assert r.exit_code == 0, r.output
    assert res.calls[-1][1]["headed"] is expected


@pytest.mark.usefixtures("resume_channel")
def test_the_engine_child_ignores_headed_for_resume_and_is_refused_anyway(repo, monkeypatch):
    monkeypatch.setenv("SIB_RELEASE_CHILD", "0" * 32)
    monkeypatch.setenv(ys.HEADED_ENV, "1")
    res = _stub_resume(monkeypatch, Resume())
    assert runner.invoke(app, _resume_args(repo, "--headed")).exit_code == 2 and res.calls == []


@pytest.mark.usefixtures("resume_channel")
@pytest.mark.parametrize("extra", [["--visibility", "unlisted"], ["--visibility", "public", "--publish-at", "2031-01-02T07:00"]],
                         ids=["unlisted", "scheduled"])
def test_an_unlisted_or_scheduled_resume_without_a_terminal_is_refused_before_any_browser(repo, monkeypatch, extra):
    """Why (F-2): every non-private resume is the gate's. Without a person at a terminal nothing is opened."""
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    res = _stub_resume(monkeypatch, Resume())
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo, *extra))
    assert r.exit_code == 2 and res.calls == [] and _yaml(repo) == before


@pytest.mark.usefixtures("resume_channel")
def test_an_unlisted_resume_at_a_terminal_records_nothing(repo, monkeypatch):
    """Why (F-12): the id is recorded only when the final visibility is public or scheduled."""
    _human(monkeypatch)
    res = _stub_resume(monkeypatch, Resume())
    before = _yaml(repo)
    r = runner.invoke(app, _resume_args(repo, "--visibility", "unlisted"))
    assert r.exit_code == 0 and len(res.calls) == 1 and _yaml(repo) == before
    assert res.calls[0][0].visibility == "unlisted"


@pytest.mark.usefixtures("resume_channel")
def test_a_scheduled_resume_at_a_terminal_records_the_id(repo, monkeypatch):
    _human(monkeypatch)
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo, "--visibility", "public", "--publish-at", "2031-01-02T07:00"))
    assert r.exit_code == 0 and f"https://youtu.be/{ID}" in _yaml(repo)


@pytest.mark.usefixtures("resume_channel")
def test_a_different_id_already_recorded_refuses_the_resume(repo, monkeypatch):
    """Why (F-5): a second video must never be finished for an episode that already has one."""
    meta = yaml.safe_load(_yaml(repo))
    meta["episode"]["links"] = {"youtube_full": "https://youtu.be/BBBBBBBBBBB"}
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 2 and res.calls == [] and "finishing a second video" in r.output


def test_the_plan_prints_the_template_description_and_where_each_block_came_from(repo, monkeypatch):
    """Why: the owner reviews the dry-run text before a go; the markers show which parts are show-wide and which
    come from the episode, so a wrong hook or a missing link is spotted without reading the code."""
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo))
    assert r.exit_code == 0, r.output
    assert "Episode #46 of “Can I get that software in blue?”" in r.output and "Our website:" in r.output
    assert "description blocks (block: where it came from):" in r.output
    assert "boilerplate_intro: show-wide (episodes/_defaults.yaml youtube_description.boilerplate_intro)" in r.output
    assert "links_mentioned_block: empty, omitted" in r.output and "Chapters:" not in r.output.split("description (")[1]


def test_a_missing_guest_bio_is_refused_naming_the_key(repo, monkeypatch):
    meta = yaml.safe_load(_yaml(repo))
    meta["episode"]["long_description"] = ""
    (repo / "episodes" / "Episode46" / "SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 2 and "youtube.guest_bio" in r.output and up.calls == []


# ---- the DRAFT READY block after a finished private draft (publish_handoff) --------------------------------------

HANDOFF = "DRAFT READY FOR YOUR CLICK"


def test_a_private_upload_prints_the_draft_ready_block_after_it_is_recorded(repo, monkeypatch):
    """Why: the owner's next step is a click in Studio. The block gives the link and the checklist, not a search."""
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL", raising=False)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert HANDOFF in r.output and f"https://studio.youtube.com/video/{ID}/edit" in r.output
    assert r.output.index(f"recorded {ID}") < r.output.index(HANDOFF)


def test_a_dry_run_prints_no_block(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--dry-run"))
    assert HANDOFF not in r.output


def test_a_failed_upload_prints_no_block(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload(raises=ys.StudioError("details-form", "the form did not appear")))
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 1 and HANDOFF not in r.output


def test_a_public_upload_prints_a_one_line_note_and_no_block(repo, monkeypatch):
    """Why: a public or unlisted upload is already live; there is no click for the owner to make."""
    _human(monkeypatch)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public"))
    assert r.exit_code == 0, r.output
    assert HANDOFF not in r.output and "no click is needed" in r.output


def test_a_private_resume_prints_the_block_and_a_public_resume_does_not(repo, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0 and HANDOFF in r.output and f"/video/{ID}/edit" in r.output
    _human(monkeypatch)
    monkeypatch.setattr(pub, "wait_public", lambda vid, **kw: True)
    r = runner.invoke(app, _resume_args(repo, "--visibility", "public"))
    assert r.exit_code == 0 and HANDOFF not in r.output


def test_a_resume_dry_run_prints_no_block(repo, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo, "--dry-run"))
    assert HANDOFF not in r.output


def test_a_plain_dry_run_prints_the_plan_and_no_block(repo, monkeypatch):
    """Why: the plain dry run is the branch that reaches the plan printer. A draft has not been made, so no block."""
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo))
    assert r.exit_code == 0 and "dry run" in r.output and HANDOFF not in r.output


# ---- PR 18 round 1 (F-1, F-8, F-7, F-9, F-3, F-14): the handoff never changes the exit code -------------------

def _metadata_path(root: Path) -> Path:
    return root / "episodes/Episode46/SIB_E46_metadata.yaml"


@pytest.mark.parametrize("failure", ["naive-publish-at", "settings-raises", "block-raises"],
                         ids=["naive-publish-at", "settings-raises", "block-raises"])
def test_a_handoff_failure_after_the_id_is_recorded_keeps_exit_zero_and_the_id(repo, monkeypatch, failure):
    """Why (F-1, F-8): the upload succeeded and the id is recorded. The block is advisory: its failure says so on
    stderr and leaves the exit code and the recorded id alone."""
    if failure == "naive-publish-at":
        meta = yaml.safe_load(_metadata_path(repo).read_text())
        meta["youtube"] = {"publish_at": "2031-01-02T07:00:00"}
        _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    elif failure == "settings-raises":
        monkeypatch.setattr(pub, "youtube_settings", lambda meta: (_ for _ in ()).throw(RuntimeError("boom")))
    else:
        monkeypatch.setattr(pub, "publish_handoff", lambda *a, **k: (_ for _ in ()).throw(KeyError("x")))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert f"recorded {ID}" in r.stdout
    assert "handoff block not printed" in r.stderr and "the video id above is recorded" in r.stderr


def test_a_non_mapping_youtube_value_is_refused_before_the_upload_naming_the_key(repo, monkeypatch):
    """F-15 (PR 20): the description builder reads `youtube:`; a string used to crash it with AttributeError, and
    PR 18 relied on that value to break the handoff after the upload. It is now refused up front with the key
    named and nothing is uploaded, which is better than a half-configured upload; the handoff-failure tests
    use the other failure modes."""
    meta = yaml.safe_load(_metadata_path(repo).read_text())
    meta["youtube"] = "private"
    _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 2 and "youtube: must be a mapping" in r.output and up.calls == []


def test_a_handoff_note_goes_to_stderr(repo, monkeypatch):
    """Why (c6, c7): the note is for the operator's error stream, not the stdout the owner reads."""
    monkeypatch.setattr(pub, "youtube_settings", lambda meta: (_ for _ in ()).throw(RuntimeError("boom")))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert "handoff block not printed" in r.stderr and "handoff block not printed" not in r.stdout


def test_a_working_handoff_prints_the_block_to_stdout_and_nothing_to_stderr(repo, monkeypatch):
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert HANDOFF in r.stdout and HANDOFF not in r.stderr and "handoff block not printed" not in r.stderr


def test_a_scheduled_public_upload_is_not_described_as_live(repo, monkeypatch):
    """Why (F-9): a future publish time means the video is not live yet; saying 'live as public' is false."""
    _human(monkeypatch)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload", "--visibility", "public", "--publish-at", "2031-01-02T07:00"))
    assert r.exit_code == 0, r.output
    assert "scheduled for 2031-01-02 07:00 EST" in r.output and "goes live then" in r.output
    assert "live as public" not in r.output


def test_the_block_shows_the_thumbnail_the_run_used(repo, monkeypatch):
    """Why (F-3): a --thumbnail override is what the owner must upload in Studio; the metadata's path is wrong then."""
    other = repo / "other.png"
    other.write_bytes(png_bytes(1280, 720, total=100))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, ["46", "--video", str(repo / "episodes/Episode46/Episode46_Final.mp4"),
                            "--thumbnail", str(other), "--upload"])
    assert r.exit_code == 0, r.output
    # a long path may be split across lines (only URLs are kept whole), so compare it without whitespace
    assert "Thumbnail:upload" + str(other) in "".join(r.stdout.split())


def test_the_block_says_the_id_is_recorded_and_where(repo, monkeypatch):
    """Why (F-14): the block is printed after the record. It must say so, and say where the id lives."""
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and "Recorded: yes" in r.stdout and "episode.links.youtube_full" in r.stdout


def test_the_block_names_the_planned_visibility_not_the_run_state_only(repo, monkeypatch):
    """Why (c12): a private upload's block says the run left it private; the metadata's target is separate."""
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert "Studio state now: private" in r.stdout and "Planned in the metadata: public" in r.stdout


def test_a_channel_that_cannot_be_read_still_prints_the_block_without_the_content_list(repo, monkeypatch):
    """Why (c10): an unreadable channel setting is not a reason to hide the block; the list link is just omitted."""
    _stub_upload(monkeypatch, Upload())
    monkeypatch.setattr(ys, "configured_channel",
                        lambda: (_ for _ in ()).throw(ys.SpecError("bad channel")))
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and HANDOFF in r.stdout and "Content list: not shown" in r.stdout


def test_a_readable_channel_is_in_the_block_as_the_content_list_link(repo, monkeypatch):
    """Why (c9): the list link uses the configured channel, not a missing value."""
    _stub_upload(monkeypatch, Upload())
    monkeypatch.setattr(ys, "configured_channel", lambda: "UC" + "d" * 22)
    r = runner.invoke(app, _args(repo, "--upload"))
    assert f"https://studio.youtube.com/channel/UC{'d' * 22}/videos/upload" in r.stdout


def test_an_unlisted_resume_prints_no_block(repo, monkeypatch):
    """Why (c3): only a private draft is handed to the owner; unlisted is already out."""
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    _human(monkeypatch)
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo, "--visibility", "unlisted"))
    assert r.exit_code == 0 and HANDOFF not in r.output


# ---- PR 18 round 2 (F-17, F-20, F-21, F-18): the stderr advisory is one debuggable line; the state comes from the
# metadata; the CLI path carries now and redact -------------------------------------------------------------------

def _boom(*args, **kwargs):
    raise RuntimeError("first line\nsecond line\tand a tab")


def test_the_advisory_is_exactly_one_stderr_line_with_its_location(repo, monkeypatch):
    """Why (F-20, F-21): one line the owner can grep, with the exception type and where it came from. Multi-line text
    in the message must not spread over several lines."""
    monkeypatch.setattr(pub, "publish_handoff", _boom)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0
    lines = [line for line in r.stderr.splitlines() if line.strip()]
    assert len(lines) == 1, lines
    assert "handoff block not printed (RuntimeError: first line second line and a tab at " in lines[0]
    assert "test_publish_episode_youtube.py:_boom" in lines[0]
    assert "the video id above is recorded" in lines[0]


def test_the_advisory_reason_is_capped_at_200_characters(repo, monkeypatch):
    monkeypatch.setattr(pub, "publish_handoff", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x" * 500)))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    line = [ln for ln in r.stderr.splitlines() if "handoff block not printed" in ln][0]
    reason = line.split("(", 1)[1].split(" at ", 1)[0]
    assert len(reason) <= len("RuntimeError: ") + 200


def test_a_secret_shaped_handoff_error_is_redacted_on_stderr(repo, monkeypatch):
    """Why (F-18): an exception text can carry a secret. The advisory is printed through the same redaction as the rest."""
    monkeypatch.setattr(pub, "publish_handoff", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("POSTIZ_TOKEN=abc123secretvalue")))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert "abc123secretvalue" not in r.stderr and "<redacted>" in r.stderr


def test_a_past_publish_time_reaches_the_block_from_the_cli(repo, monkeypatch):
    """Why (F-18): the CLI passes the clock. A past time in the metadata must warn in the printed block."""
    meta = yaml.safe_load(_metadata_path(repo).read_text())
    meta["youtube"] = {"visibility": "public", "publish_at": "2001-01-02T07:00:00-05:00"}
    _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and "publish_at is in the past" in r.stdout


def test_the_recorded_state_is_read_from_the_metadata_for_a_resume(repo, monkeypatch):
    """Why (F-17): an id the upload already recorded must not be described as not recorded."""
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    meta = yaml.safe_load(_metadata_path(repo).read_text())
    meta["episode"]["links"] = {"youtube_full": f"https://youtu.be/{ID}"}
    _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0 and "Recorded: yes" in r.stdout and "Recorded: no" not in r.stdout


def test_a_resume_of_an_unrecorded_draft_says_not_recorded(repo, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert "Recorded: no" in r.stdout and "Recorded: yes" not in r.stdout


def test_a_failed_block_after_a_resume_says_the_id_is_not_recorded(repo, monkeypatch):
    """Why (F-18): the not-recorded note must not claim a recording that did not happen."""
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    monkeypatch.setattr(pub, "youtube_settings", lambda meta: (_ for _ in ()).throw(RuntimeError("boom")))
    _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0
    assert "the video id above is not recorded" in r.stderr


def test_a_metadata_that_cannot_be_read_after_the_record_is_said_not_checkable(repo, monkeypatch):
    """Why (mutant: 'not checkable' mislabelled): when the metadata cannot be read at print time, whether the id is
    recorded is not known, and the advisory must say so instead of guessing."""
    real_load = pub._load_metadata

    def load_unless_printing(episode):
        import sys as _sys
        if _sys._getframe(1).f_code.co_name == "_print_handoff":
            raise FileNotFoundError("metadata vanished after the record")
        return real_load(episode)
    monkeypatch.setattr(pub, "_load_metadata", load_unless_printing)
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0 and f"recorded {ID}" in r.stdout
    assert "the video id above is not checkable (the metadata did not load)" in r.stderr


# ---- Studio "Title and description language" -------------------------------------------------------------

def test_the_upload_spec_carries_the_metadata_language(repo, monkeypatch):
    """Why: the Studio step must set what the metadata says, not a constant."""
    meta = yaml.safe_load(_metadata_path(repo).read_text())
    meta["youtube"] = {"language": "en-GB"}
    _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert up.calls[0].language == "en-GB"


def test_the_upload_spec_language_is_the_show_default_when_the_metadata_says_nothing(repo, monkeypatch):
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert up.calls[0].language == "en-US"


def test_an_unknown_language_tag_refuses_the_upload_before_the_browser_and_names_the_tag(repo, monkeypatch):
    meta = yaml.safe_load(_metadata_path(repo).read_text())
    meta["youtube"] = {"language": "tlh"}
    _metadata_path(repo).write_text(yaml.safe_dump(meta, sort_keys=False))
    up = _stub_upload(monkeypatch, Upload(raises=AssertionError("uploaded with an unmapped language")))
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code != 0 and up.calls == []
    assert "tlh" in r.output


# ---- PR 21 round 1: the language ladder is total (F-1, F-3, F-4/F-7) --------------------------------------------

def _settings_broken(meta):
    raise RuntimeError("settings broken")


def _meta_language(root, tag):
    meta = yaml.safe_load(_metadata_path(root).read_text())
    meta["youtube"] = {"language": tag}
    _metadata_path(root).write_text(yaml.safe_dump(meta, sort_keys=False))


def test_the_ladder_uses_the_resolved_settings_first():
    assert pub._studio_language({"youtube": {"language": "en-GB"}}) == "en-GB"


def test_when_settings_fail_the_episodes_own_language_is_used_and_said(monkeypatch, capsys):
    """Why (F-3): an en-GB episode must not silently become en-US because an unrelated setting is broken."""
    monkeypatch.setattr(pub, "youtube_settings", _settings_broken)
    assert pub._studio_language({"youtube": {"language": "en-GB"}}) == "en-GB"
    assert "en-GB" in capsys.readouterr().err


def test_when_settings_fail_and_the_episode_has_none_the_show_default_is_used(monkeypatch, capsys):
    monkeypatch.setattr(pub, "youtube_settings", _settings_broken)
    monkeypatch.setattr(pub, "load_defaults", lambda: {"youtube": {"language": "en-US"}})
    assert pub._studio_language({"youtube": "private"}) == "en-US"
    assert "en-US" in capsys.readouterr().err


@pytest.mark.parametrize("defaults", ["raises", "missing-file", "no-language", "not-a-mapping"])
def test_when_nothing_yields_a_language_there_is_none_and_it_is_loud(monkeypatch, capsys, defaults):
    """Why (F-4/F-7): never crash and never guess: None, and a stderr line telling the owner to set it by hand."""
    monkeypatch.setattr(pub, "youtube_settings", _settings_broken)

    def load():
        if defaults == "raises":
            raise ValueError("defaults invalid")
        if defaults == "missing-file":
            raise FileNotFoundError("no such file _defaults.yaml")
        return {"youtube": {}} if defaults == "no-language" else {"youtube": "x"}
    monkeypatch.setattr(pub, "load_defaults", load)
    assert pub._studio_language({}) is None
    err = capsys.readouterr().err
    assert "language NOT set:" in err and "set Title and description language by hand" in err


def test_the_upload_still_goes_ahead_without_a_language(repo, monkeypatch):
    monkeypatch.setattr(pub, "youtube_settings", _settings_broken)
    monkeypatch.setattr(pub, "load_defaults", lambda: (_ for _ in ()).throw(ValueError("defaults invalid")))
    up = _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert up.calls[0].language is None
    assert "language NOT set:" in r.stderr


def test_the_handoff_says_set_it_by_hand_when_the_run_set_no_language(repo, monkeypatch):
    real = pub.youtube_settings
    calls = {"n": 0}

    def settings(meta):  # the build of the spec fails; the handoff, later, resolves
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("settings broken")
        return real(meta)
    monkeypatch.setattr(pub, "youtube_settings", settings)
    monkeypatch.setattr(pub, "load_defaults", lambda: (_ for _ in ()).throw(ValueError("defaults invalid")))
    _stub_upload(monkeypatch, Upload())
    r = runner.invoke(app, _args(repo, "--upload"))
    assert r.exit_code == 0, r.output
    assert "Language: NOT set by this run: set it by hand" in r.stdout


@pytest.mark.usefixtures("resume_channel")
def test_resume_passes_the_metadata_language_into_the_spec(repo, monkeypatch):
    """Why (F-1): resume must set what the episode says, not a constant."""
    _meta_language(repo, "en-GB")
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0, r.output
    assert res.calls[0][0].language == "en-GB"


@pytest.mark.usefixtures("resume_channel")
def test_a_resume_that_set_no_language_says_so_in_the_handoff(repo, monkeypatch):
    real = pub.youtube_settings
    calls = {"n": 0}

    def settings(meta):  # building the spec fails; the handoff, later, resolves
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("settings broken")
        return real(meta)
    monkeypatch.setattr(pub, "youtube_settings", settings)
    monkeypatch.setattr(pub, "load_defaults", lambda: (_ for _ in ()).throw(ValueError("defaults invalid")))
    res = _stub_resume(monkeypatch, Resume())
    r = runner.invoke(app, _resume_args(repo))
    assert r.exit_code == 0, r.output
    assert res.calls[0][0].language is None
    assert "Language: NOT set by this run: set it by hand" in r.stdout
