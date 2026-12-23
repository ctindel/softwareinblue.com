"""The three Buffer commands through the real typer app, against FakeBuffer and FakeGws.

Why: dry run must be the default and touch nothing; --post must need a person (or the engine's verified child);
an id must be recorded only after Buffer returns one; a second run must never post again; and a run that may
have created a post must stop until someone checks Buffer.
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Optional

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, drive_share, human_gate, posting
from scripts.podcast_lib.buffer_client import BufferClient
from scripts.podcast_lib.release import grants
from scripts.podcast_lib.release.grants import GrantStore
from tests.buffer_fakes import (CH_CHAD, CH_PAGE, CHANNELS_B, FAR_FUTURE, KEY_B, ORG_B, TEST_KEY, FakeBuffer,
                                FakeGws)
from tests.release_fakes import META

RUNNER = CliRunner()
REAL_CLIENT = BufferClient
TEMPLATES = {
    "episode_long": "{guest_name} | YT {episode_youtube_full} | Spotify {episode_spotify}\n{footer}",
    "episode_twitter": "{guest_name} {episode_spotify}",
    "clip_long": "Clip {clip_number}: {clip_description} {clip_youtube}\n{footer}",
    "clip_twitter": "Clip {clip_number}: {clip_description}",
    "footer": "Subscribe at https://softwareinblue.com",
}
def _now() -> datetime:
    """The engine's token expires 10 minutes after it is issued: issue it at the real time."""
    return datetime.now(timezone.utc)


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    ep_dir = repo / "episodes" / "Episode46"
    ep_dir.mkdir(parents=True)
    meta = copy.deepcopy(META)
    meta["episode"]["links"] = {"youtube_full": "https://youtu.be/AAAAAAAAAAA",
                                "spotify": "https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"}
    meta["templates"] = dict(TEMPLATES)
    meta["clips"] = [{"number": 1, "timestamp_start": "00:10:00", "timestamp_end": "00:11:30",
                      "overlay_text": "Tests are a physical violence", "description": "why tests hurt",
                      "links": {"youtube": "https://youtu.be/BBBBBBBBBBB"}}]
    meta_path = ep_dir / "SIB_E46_metadata.yaml"
    meta_path.write_text(yaml.safe_dump(meta, sort_keys=False))
    media = tmp_path / "media"
    media.mkdir()
    for v in ("V", "H"):
        (media / f"SIB_E46_clip1{v}.mov").write_bytes(b"mov")

    fake = FakeBuffer()
    fake_b = FakeBuffer()  # account b: X and Instagram; Facebook is not connected
    fake_b.channels = [dict(c) for c in CHANNELS_B]
    fake_b.accounts = [{"organizationId": ORG_B, "name": "My Organization", "limits": {"scheduledPosts": 10}}]
    gws = FakeGws()
    grants_dir = tmp_path / "grants"
    probe = {"value": clip_files.VideoInfo(1080, 1920, 60.0)}
    monkeypatch.setattr(posting, "REPO_ROOT", repo)
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: media)
    monkeypatch.setattr(drive_share, "_gws", gws)
    monkeypatch.setattr(drive_share, "verify_playable", lambda url, **kw: {"ok": True})  # no network in these tests
    monkeypatch.setattr(drive_share, "_scheduled_refs", lambda fid: [])
    monkeypatch.setattr(drive_share, "LEDGER_PATH", tmp_path / "cfg" / "shares.json")
    monkeypatch.setattr(grants, "default_dir", lambda: grants_dir)
    monkeypatch.setattr(clip_files, "probe_video", lambda path, **kw: probe["value"])
    monkeypatch.setattr(bc, "BufferClient", lambda key, **kw: REAL_CLIENT(
        key, transport=(fake_b if key == KEY_B else fake).transport(), sleep=lambda s: None))
    monkeypatch.setattr(bc, "load_key", lambda *a, account="a", **k: KEY_B if account == "b" else TEST_KEY)
    monkeypatch.setattr(bp.time, "sleep", lambda s: None)
    monkeypatch.delenv("SIB_RELEASE_CHILD", raising=False)
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.delenv(bc.PROFILE_ENV, raising=False)
    return type("World", (), {"meta_path": meta_path, "media": media, "fake": fake, "fake_b": fake_b, "gws": gws,
                              "grants_dir": grants_dir, "probe": probe, "monkeypatch": monkeypatch})


def person(world, present: bool = True, typed: Optional[str] = None) -> None:
    """A person at the terminal. They read the confirmation digest from the prompt and type it back (`typed`
    overrides what they type, to test a wrong answer)."""
    world.monkeypatch.setattr(human_gate, "_stdin_tty", lambda: present)
    world.monkeypatch.setattr(human_gate, "_stdout_tty", lambda: present)

    def ask(prompt: str = "") -> str:
        if typed is not None:
            return typed
        found = re.search(r"Type ([0-9a-f]{8}) ", prompt)
        return found.group(1) if found else ""
    world.monkeypatch.setattr("builtins.input", ask)


def yaml_of(world) -> dict:
    return yaml.safe_load(world.meta_path.read_text())


def set_yaml(world, edit) -> None:
    m = yaml_of(world)
    edit(m)
    world.meta_path.write_text(yaml.safe_dump(m, sort_keys=False))


def run(*args: str):
    return RUNNER.invoke(app, list(args))


CLIP_SOCIAL = ["publish-clip-socials", "46", "1", "--publish-at", "2031-01-10T10:00"]
CLIP_YT = ["publish-clip-youtube", "46", "1", "--publish-at", "2031-01-10T10:00"]


# ---- the engine's child: a clip command never takes the engine's token ----------------------------

def test_the_clip_commands_do_not_accept_the_engine_token(world, monkeypatch):
    """Why: the engine only ever starts the episode announcement. A clip post needs a person at the terminal."""
    token = secrets.token_hex(16)
    GrantStore(world.grants_dir, 46).issue_child("go:youtube_publish", token, _now())
    monkeypatch.setenv("SIB_RELEASE_CHILD", token)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and world.gws.calls == [] and world.fake.tool_calls("create_post") == []


# ---- clip socials: both variants, hosted on Drive -----------------------------------------------

def test_clip_socials_dry_run_shows_eight_payloads_sizes_and_touches_no_drive(world):
    r = run(*CLIP_SOCIAL)
    assert r.exit_code == 0, r.output
    assert r.output.count('"mode": "customScheduled"') == 6  # LinkedIn page, X, Instagram: each V and H
    assert "not connected: Facebook Reel clip 1 V" in r.output
    assert "SIB_E46_clip1V.mov" in r.output and "SIB_E46_clip1H.mov" in r.output
    assert "sha256" in r.output and " bytes" in r.output
    assert "PUBLIC" in r.output and "ctindel@elastic.co" in r.output
    assert world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_clip_socials_without_a_person_refuses_before_drive_or_buffer_writes(world):
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_clip_socials_posts_each_variant_on_each_channel_with_its_own_drive_link(world):
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    posts = world.fake.tool_calls("create_post") + world.fake_b.tool_calls("create_post")
    assert len(posts) == 6  # the company page, not the personal profile
    ids = {}
    for p in posts:
        url = p["assets"][0]["video"]["url"]
        assert url.startswith("https://drive.usercontent.google.com/download?id=")
        file_id = url.split("id=")[1].split("&")[0]
        ids[file_id] = ids.get(file_id, 0) + 1
    assert len(ids) == 2 and set(ids.values()) == {3}  # one file per variant, each used on the page, X and Instagram
    recorded = yaml_of(world)["clips"][0]["links"]["buffer"]
    assert set(recorded) == {"linkedin_page_V", "linkedin_page_H", "b_x_V", "b_instagram_V", "b_x_H", "b_instagram_H"}
    assert recorded["b_x_V"]["account"] == "b" and recorded["linkedin_page_V"]["account"] == "a"


def test_the_two_variants_do_not_block_each_other_as_duplicates(world):
    """V and H share text and time on the same channel. Only their media differs; the run must not refuse."""
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output


def test_clip_socials_refuses_a_missing_variant_before_any_drive_call(world):
    person(world)
    (world.media / "SIB_E46_clip1H.mov").unlink()
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "no local clip file" in r.output
    assert not any("--upload" in c or "permissions" in c for c in world.gws.calls)  # reads only, nothing shared


def test_two_files_for_one_variant_refuse_and_name_both(world):
    (world.media / "SIB_E46_clip1V.mp4").write_bytes(b"x")
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "keep one" in r.output and world.gws.calls == []


def test_a_container_buffer_does_not_take_needs_transcoding_before_any_upload(world):
    (world.media / "SIB_E46_clip1H.mov").unlink()
    (world.media / "SIB_E46_clip1H.mxf").write_bytes(b"x")
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "needs transcoding" in r.output and world.gws.calls == []


def test_an_mp4_or_webm_clip_is_accepted_and_uploaded_with_its_own_mime(world):
    (world.media / "SIB_E46_clip1H.mov").unlink()
    (world.media / "SIB_E46_clip1H.webm").write_bytes(b"webm")
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    uploads = [c for c in world.gws.calls if "--upload" in c]
    mimes = {c[c.index("--upload-content-type") + 1] for c in uploads}
    assert mimes == {"video/quicktime", "video/webm"}


def test_a_symlinked_clip_file_is_refused(world, tmp_path):
    target = tmp_path / "elsewhere.mov"
    target.write_bytes(b"x")
    (world.media / "SIB_E46_clip1H.mov").unlink()
    (world.media / "SIB_E46_clip1H.mov").symlink_to(target)
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "symlink" in r.output and world.gws.calls == []


def test_clip_socials_rejects_an_unknown_variant(world):
    r = run(*CLIP_SOCIAL, "--variants", "X")
    assert r.exit_code == 2


def test_clip_socials_variants_option_narrows_the_posts(world):
    person(world)
    r = run(*CLIP_SOCIAL, "--variants", "V", "--post")
    assert r.exit_code == 0, r.output
    assert len(world.fake.tool_calls("create_post")) + len(world.fake_b.tool_calls("create_post")) == 3


def test_clip_socials_channels_option_narrows_the_channels(world):
    person(world)
    r = run(*CLIP_SOCIAL, "--channels", "linkedin_page", "--post")
    assert r.exit_code == 0, r.output
    posts = world.fake.tool_calls("create_post")
    assert len(posts) == 2 and {p["channelId"] for p in posts} == {CH_PAGE}


def test_clip_socials_tbd_placeholder_refuses_the_post(world):
    """Why: an empty YAML field renders as <TBD: key>; posting that is a public mistake."""
    set_yaml(world, lambda m: m["clips"][0].__setitem__("description", ""))
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "<TBD" in r.output and world.fake.calls == []


def test_clip_socials_a_cap_too_small_on_one_account_refuses_only_that_account(world):
    """Why: each account has its own plan cap. Account a is full: its two posts are refused with the numbers,
    nothing is created on it, and account b (its own cap) still posts its four."""
    world.fake.scheduled(9, due="2030-06-01T09:00:00-04:00")
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 1, r.output
    assert "account a: refused, nothing created for it" in r.output
    assert "this run needs 2 slots; 1 are free" in r.output
    assert world.fake.tool_calls("create_post") == []
    assert len(world.fake_b.tool_calls("create_post")) == 4


def test_clip_socials_a_second_run_skips_what_is_recorded_and_refuses_nothing(world):
    person(world)
    run(*CLIP_SOCIAL, "--post")
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    assert r.output.count("skipped LinkedIn") == 2  # the company page's V and H, already recorded
    assert len(world.fake.tool_calls("create_post")) == 2
    assert len(world.fake_b.tool_calls("create_post")) == 4  # account b's four were recorded too: none again


# ---- clip YouTube Short -------------------------------------------------------------------------

def test_clip_youtube_dry_run_is_a_short_for_a_vertical_file_under_three_minutes(world):
    r = run(*CLIP_YT)
    assert r.exit_code == 0, r.output
    assert '"type": "short"' in r.output and "type: short (" in r.output
    assert '"categoryId": "22"' in r.output
    assert '"madeForKids": false' in r.output and '"privacy": "public"' in r.output
    assert "duration 60.0s" in r.output and "1080x1920" in r.output
    assert world.fake.tool_calls("create_post") == []


def test_clip_youtube_vertical_over_three_minutes_is_a_regular_video(world):
    world.probe["value"] = clip_files.VideoInfo(1080, 1920, 200.0)
    r = run(*CLIP_YT)
    assert r.exit_code == 0, r.output
    assert '"type": "regularVideo"' in r.output and "over 180s" in r.output


def test_clip_youtube_horizontal_variant_is_always_regular_video(world):
    world.probe["value"] = clip_files.VideoInfo(1920, 1080, 30.0)
    r = run(*CLIP_YT, "--variant", "H")
    assert r.exit_code == 0, r.output
    assert '"type": "regularVideo"' in r.output and "horizontal (H) file" in r.output


def test_clip_youtube_longer_than_fifteen_minutes_is_refused_from_the_file(world):
    world.probe["value"] = clip_files.VideoInfo(1920, 1080, 901.0)
    r = run(*CLIP_YT, "--variant", "H")
    assert r.exit_code == 2 and "over Buffer regularVideo limit" in r.output


def test_clip_youtube_without_ffprobe_fails_loud_before_any_post(world, monkeypatch):
    def missing(path, **kw):
        raise clip_files.FFProbeError("ffprobe is not installed (brew install ffmpeg)")
    monkeypatch.setattr(clip_files, "probe_video", missing)
    person(world)
    r = run(*CLIP_YT, "--post")
    assert r.exit_code == 2 and "ffprobe is not installed" in r.output
    assert world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_clip_youtube_title_is_the_channel_format_not_the_overlay_text(world):
    """Every clip on the channel is `Episode N | Clip M | Guest Name | Title at Company`, Short or 16:9."""
    for variant in ("V", "H"):
        r = run(*CLIP_YT, "--variant", variant)
        assert r.exit_code == 0, r.output
        assert '"title": "Episode 46 | Clip 1 | Jenny White | CRO at Televerde"' in r.output
        assert "Tests are a physical violence\"" not in r.output


def test_clip_youtube_title_with_angle_brackets_is_refused(world):
    set_yaml(world, lambda m: m["episode"]["guest"].__setitem__("short_title", "CRO <at> Televerde"))
    r = run(*CLIP_YT)
    assert r.exit_code == 2 and "'<' or '>'" in r.output


def test_clip_youtube_title_over_100_characters_is_refused_before_any_post(world):
    set_yaml(world, lambda m: m["episode"]["guest"].__setitem__("short_title", "t" * 80))
    person(world)
    r = run(*CLIP_YT, "--post")
    assert r.exit_code == 2 and "limit is 100" in r.output and "short_title" in r.output
    assert world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_clip_youtube_post_records_under_the_clip_and_sends_the_vertical_file(world):
    person(world)
    r = run(*CLIP_YT, "--post")
    assert r.exit_code == 0, r.output
    (post,) = world.fake.tool_calls("create_post")
    assert post["metadata"]["youtube"]["type"] == "short"
    assert post["assets"][0]["video"]["url"].startswith("https://drive.usercontent.google.com/")
    assert "youtube_V" in yaml_of(world)["clips"][0]["links"]["buffer"]


def test_clip_youtube_horizontal_records_under_youtube_h(world):
    person(world)
    r = run(*CLIP_YT, "--variant", "H", "--post")
    assert r.exit_code == 0, r.output
    assert "youtube_H" in yaml_of(world)["clips"][0]["links"]["buffer"]


def test_clip_youtube_post_without_a_person_is_refused(world):
    r = run(*CLIP_YT, "--post")
    assert r.exit_code == 2 and world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_clip_youtube_a_timed_out_post_keeps_its_marker_and_refuses_a_rerun(world, monkeypatch):
    person(world)
    original = world.fake.handler
    seen = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("method") == "tools/call" and body["params"]["name"] == "create_post":
            seen["n"] += 1
            raise httpx.ReadTimeout("slow", request=request)
        return original(request)
    monkeypatch.setattr(bc, "BufferClient", lambda key, **kw: REAL_CLIENT(
        key, transport=httpx.MockTransport(handler), sleep=lambda s: None))
    r = run(*CLIP_YT, "--post")
    assert r.exit_code == 1 and "--force" in r.output
    assert "youtube_V" in yaml_of(world)["clips"][0]["links"]["buffer_pending"]
    assert run(*CLIP_YT, "--post").exit_code == 2  # refused until someone checks Buffer
    assert seen["n"] == 1


def test_execute_never_overwrites_a_recorded_id_or_posts_it_again(world):
    """Why: the already-recorded check is the first line of defence; the recorded id must survive a run on its own."""
    def record_first(data):
        data["clips"][0]["links"] = {"buffer": {"youtube_V": {"post_id": "first"}}}
    from scripts.podcast_lib.yaml_io import update_yaml
    update_yaml(world.meta_path, record_first)
    planned = [bp.Planned("youtube", "youtube_V", "YouTube clip 1 V", None,
                          bc.build_create_args(channel_id="", text="t", due_at="2031-01-10T10:00:00-05:00"))]
    result = bp.execute(gate=lambda: None, planned=planned, org_keys=("youtube",), meta_path=world.meta_path,
                        locate=bp.clip_locator(1), client_factory=lambda: BufferClient(
                            TEST_KEY, transport=world.fake.transport()))
    assert result.skipped == ["youtube_V"] and result.created == []
    assert world.fake.tool_calls("create_post") == []
    assert yaml_of(world)["clips"][0]["links"]["buffer"]["youtube_V"]["post_id"] == "first"


# ---- C/D/E/G/L4: the rerun, the rewritten URL, the digest, the playable check, the lock, the session order -----

REAL_VERIFY = drive_share.verify_playable  # captured before the fixture stubs it


def _clip_text(world) -> str:
    return posting.render_clip_post(yaml_of(world), 1)


def _due() -> str:
    return bc.eastern_due_at("2031-01-10T10:00")


def test_a_timed_out_create_then_forced_rerun_refuses_and_creates_nothing(world):
    """Why (C): the post reached Buffer and the answer was lost. The forced rerun must find it by channel, text and
    time, and refuse, with no second create (the clip payload carries its Drive asset)."""
    world.fake.raise_after_store = httpx.ReadTimeout("answer lost")
    person(world)
    first = run(*CLIP_SOCIAL, "--post", "--variants", "V", "--channels", "linkedin_page")
    assert first.exit_code == 1 and "pending marker for linkedin_page_V" in first.output
    assert len(world.fake.posts) == 1  # Buffer has it
    world.fake.raise_after_store = None
    before = len(world.fake.tool_calls("create_post"))
    second = run(*CLIP_SOCIAL, "--post", "--force", "--variants", "V", "--channels", "linkedin_page")
    assert second.exit_code == 2 and "already exists" in second.output
    assert len(world.fake.tool_calls("create_post")) == before  # zero extra creates


def test_a_forced_rerun_refuses_a_matching_post_whose_video_url_buffer_rewrote(world):
    """Why (C): Buffer may rewrite the asset URL. With a pending marker, media is ignored: text and time decide."""
    world.fake.posts.append({"id": "p-rewritten", "channelId": CH_PAGE, "text": _clip_text(world), "dueAt": _due(),
                             "status": "scheduled", "assets": [{"video": {"url": "https://rewritten.example/v"}}]})
    set_yaml(world, lambda m: m["clips"][0]["links"].update(buffer_pending={
        "linkedin_page_V": {"channel": "x", "text_sha256": "0", "at": "2031-01-01T00:00:00+00:00"}}))
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--force", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 2 and "already exists" in r.output
    assert world.fake.tool_calls("create_post") == []


def test_an_unforced_run_treats_a_same_text_post_with_another_video_as_the_sibling_variant(world):
    """Why (C): V and H share text and time. A node that carries a different video is the other variant, not a dup."""
    world.fake.posts.append({"id": "p-other", "channelId": CH_PAGE, "text": _clip_text(world), "dueAt": _due(),
                             "status": "scheduled", "assets": [{"video": {"url": "https://other.example/h"}}]})
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 0, r.output
    assert len(world.fake.tool_calls("create_post")) == 1


def test_a_file_changed_between_the_dry_run_and_the_post_is_refused_by_the_digest(world):
    """Why (D/L4): the person approved the digest of the bytes they saw. Changed bytes change it: nothing is public."""
    person(world)
    dry = run(*CLIP_SOCIAL)
    digest = re.search(r"confirmation digest ([0-9a-f]{8})", dry.output).group(1)
    (world.media / "SIB_E46_clip1V.mov").write_bytes(b"changed bytes!")
    person(world, typed=digest)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "not confirmed" in r.output
    assert world.gws.calls == [] and world.fake.tool_calls("create_post") == []


def test_the_episode_number_is_no_longer_the_confirmation(world):
    """Why (L4): the number printed on the screen is not what changed. Typing it back is refused."""
    person(world, typed="46")
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 2 and "not confirmed" in r.output and world.fake.tool_calls("create_post") == []


def test_a_clip_whose_link_is_html_is_never_posted_and_the_public_file_is_named(world, monkeypatch):
    """Why (E/F): Drive's interstitial is HTML. The post must not go out; the file that is already public is named."""
    monkeypatch.setattr(drive_share, "verify_playable", REAL_VERIFY)
    monkeypatch.setattr(drive_share, "probe", lambda url, **kw: {
        "ok": False, "status": 200, "content_type": "text/html", "content_length": "", "html_instead_of_video": True})
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 1 and "did not return a video" in r.output
    assert world.fake.tool_calls("create_post") == []
    assert "stay public" in r.output and "drive_share unshare" in r.output


def test_the_yaml_lock_is_free_while_the_files_are_hosted(world, monkeypatch):
    """Why (G): a slow Drive upload must not hold the metadata lock. Another run must be able to take it meanwhile."""
    seen: list[bool] = []
    real_host = drive_share.host_ref

    def host_with_lock_probe(ref, episode, **kw):
        fd = os.open(os.path.realpath(world.meta_path) + ".lock", os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(True)
            fcntl.flock(fd, fcntl.LOCK_UN)
        except BlockingIOError:
            seen.append(False)
        finally:
            os.close(fd)
        return real_host(ref, episode, **kw)
    monkeypatch.setattr(drive_share, "host_ref", host_with_lock_probe)
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 0, r.output
    assert seen == [True]


def test_the_buffer_session_is_opened_after_the_files_are_hosted(world, monkeypatch):
    """Why (CR-L5): a session opened before a long upload may expire during it. The write session is opened after."""
    events: list[str] = []
    real_client = bc.BufferClient
    real_host = drive_share.host_ref

    def factory(key, **kw):
        events.append("session")
        return real_client(key, transport=world.fake.transport(), sleep=lambda s: None)

    def host(ref, episode, **kw):
        events.append("host")
        return real_host(ref, episode, **kw)
    monkeypatch.setattr(bc, "BufferClient", factory)
    monkeypatch.setattr(drive_share, "host_ref", host)
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 0, r.output
    # Two read-only checks (the channel read before the digest, then the send's own check), then hosting, then the
    # write session. No session is open while the files upload.
    assert events == ["session", "session", "host", "session"]


# ---- two accounts: per-platform limits, isolation, retry -----------------------------------------

def test_a_clip_too_long_for_x_and_instagram_is_skipped_there_and_still_posts_on_linkedin(world):
    """Why: a 1300 s clip is over X's 1200 s and Instagram's 900 s, but within LinkedIn's 30 minutes. Each platform
    is decided on its own: the skipped ones are named with the reason and nothing is sent to them."""
    world.probe["value"] = clip_files.VideoInfo(1080, 1920, 1300.0)
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    assert "skipped X clip 1 V: 1300 s is over X's 1200 s limit" in r.output
    assert "skipped Instagram Reel clip 1 H" in r.output
    assert len(world.fake.tool_calls("create_post")) == 2
    assert world.fake_b.tool_calls("create_post") == []


def test_facebook_not_connected_is_reported_as_such_and_is_not_an_error(world):
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    assert "not connected: Facebook Reel clip 1 V" in r.output or "not connected" in r.output
    assert all(p["channelId"] != "" for p in world.fake_b.tool_calls("create_post"))


def test_a_failure_on_account_b_is_reported_and_a_rerun_does_not_repost_account_a(world):
    """Why: account b's create times out (may or may not exist). Account a's four posts were created and recorded
    before that, so the retry must skip them on account a, and must stop on b's pending marker until a person
    checks Buffer and passes --force."""
    person(world)
    world.fake_b.create_status = 500
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 1, r.output
    assert "account b: failed" in r.output and "account a: done" in r.output
    assert len(world.fake.tool_calls("create_post")) == 2

    world.fake_b.create_status = None
    r2 = run(*CLIP_SOCIAL, "--post")
    assert r2.exit_code == 2, r2.output
    assert "account b: refused" in r2.output
    assert len(world.fake.tool_calls("create_post")) == 2          # account a: nothing again
    assert "b_x_V" in yaml_of(world)["clips"][0]["links"]["buffer_pending"]

    r3 = run(*CLIP_SOCIAL, "--post", "--force")
    assert r3.exit_code == 0, r3.output
    assert len(world.fake.tool_calls("create_post")) == 2          # still two: account a was never posted again
    assert len(world.fake_b.posts) == 4                            # b's four are created, once each (the 500 stored none)


def test_a_missing_key_for_account_b_refuses_only_b(world, monkeypatch):
    real_load = bc.load_key

    def no_b(*a, account="a", **k):
        if account == "b":
            raise bc.BufferError("CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY is not set in scripts/podcast_lib/.env")
        return real_load(*a, account=account, **k)
    monkeypatch.setattr(bc, "load_key", no_b)
    dry = run(*CLIP_SOCIAL)
    assert dry.exit_code == 2 and "account b: refused" in dry.output and "channel: LinkedIn" in dry.output
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 1, r.output
    assert "account b: refused, nothing created for it" in r.output
    assert len(world.fake.tool_calls("create_post")) == 2
    assert world.fake_b.tool_calls("create_post") == []


def test_an_unknown_state_failure_on_one_account_stops_the_other_account(tmp_path, monkeypatch):
    """Why: a PublishFailed (an unknown outcome) stops every later account, so nothing is posted on top of a post that
    may exist. A ValueError after a partial run on one account is the same unknown state and must stop the rest too;
    before this it let account b post while account a's outcome was still unknown."""
    def planned(account: str, key: str) -> bp.Planned:
        return bp.Planned(channel_key=key, record_key=f"{key}_V", label=f"{key} clip 1 V", channel=None,
                          account=account, payload={"text": "t", "dueAt": "2031-01-06T07:00:00-05:00"})
    calls: list[str] = []

    def fake_execute(**kw):
        calls.append(kw["planned"][0].account)
        raise ValueError("a partial answer on account a")
    monkeypatch.setattr(bp, "execute", fake_execute)
    outcomes = bp.execute_accounts(gate=lambda: None, planned=[planned("a", "linkedin_page"), planned("b", "x")],
                                   meta_path=tmp_path / "m.yaml", locate=lambda d: d, client_factory=lambda a: None)
    assert calls == ["a"]
    assert outcomes[0].failed is not None
    assert outcomes[1].refused is not None and "not attempted" in outcomes[1].refused
    assert bp.exit_code(outcomes) == 1


def test_the_approval_digest_changes_when_a_post_image_url_changes():
    """Why: the person approves what Buffer will receive. The image (or video) URL is part of what is sent, so a
    changed URL between the dry run and --post must change the digest the person types, as a changed text does."""
    def planned(url: str) -> bp.Planned:
        return bp.Planned(channel_key="x", record_key="b_x_E", label="X episode 46", channel=None, account="b",
                          payload={"text": "t", "dueAt": "2031-01-10T10:00:00-05:00", "mode": "customScheduled",
                                   "assets": [{"image": {"url": url}}]})
    assert bp.approval_digest([planned("https://softwareinblue.com/img/a.jpg")], {}) != \
        bp.approval_digest([planned("https://softwareinblue.com/img/b.jpg")], {})


def test_a_clip_whose_only_channel_is_not_connected_schedules_nothing_and_shares_nothing(world):
    """Why: --channels facebook with Facebook not connected printed 'scheduled.' and exited 0 with nothing created. The
    run must refuse, and it must not make the clip public on Drive for a post that was never planned."""
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--channels", "facebook")
    assert r.exit_code == 2, r.output
    assert "scheduled." not in r.output
    assert world.gws.count("drive", "permissions", "create") == 0
    assert world.fake_b.tool_calls("create_post") == []


def _client_for_fake(fake: FakeBuffer) -> bc.BufferClient:
    return bc.BufferClient(TEST_KEY, transport=fake.transport(), sleep=lambda s: None)


def test_a_post_whose_video_was_never_hosted_is_refused_before_any_create(tmp_path):
    """Why (F-18): a variant can be left unhosted when its account could not be read at the preview. If the account
    reads at send time, the post must not go out with the placeholder URL as its video: refuse it before the write."""
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B]
    meta_path = tmp_path / "SIB_E46_metadata.yaml"
    meta_path.write_text("links: {}\n")
    p = bp.Planned(channel_key="x", record_key="b_x_V", label="X clip 1 V", channel=None, account="b",
                   payload=bc.build_create_args(channel_id="", text="t", due_at=FAR_FUTURE,
                                                assets=bc.linkedin_video_assets(
                                                    "<Drive direct URL, assigned on upload>")))
    with pytest.raises(bp.PublishRefused, match="never hosted"):
        bp.execute(gate=lambda: None, planned=[p], org_keys=("x",), meta_path=meta_path,
                   locate=lambda d: d, client_factory=lambda: _client_for_fake(fake), sleep=lambda s: None)
    assert fake.tool_calls("create_post") == []


STANDARD_FOOTER = (
    "Subscribe to us on your favorite social media platforms to get notified about new episodes!\n\n"
    "Our website: https://softwareinblue.com\n\n"
    "Twitter: https://twitter.com/softwareinblue\n\n"
    "LinkedIn: https://linkedin.com/company/softwareinblue\n\n"
    "Youtube:  https://youtube.com/channel/UC8qfPUKO_rPmtvuB4nV87rg\n\n"
    "TikTok: https://www.tiktok.com/@softwareinblue\n\n"
    "Apple Podcasts: https://podcasts.apple.com/us/podcast/can-i-get-that-software-in-blue/id1561899125\n\n"
    "Spotify: https://open.spotify.com/show/25r9ckggqIv6rGU8ca0WP2")


def test_the_standard_footer_passes_the_link_check_and_an_unlisted_link_does_not(world):
    """Why (owner request): every clip post ends with the show's footer, whose links come from the template in the
    metadata YAML. They must pass the link check; a link that is in no template and no link field must still fail."""
    meta = yaml_of(world)
    meta["templates"]["footer"] = STANDARD_FOOTER
    allowed = bp.link_allowlist(meta)
    bc.validate_public_text("Clip 1 text\n" + STANDARD_FOOTER, field="t", allowed_links=allowed,
                            handles=("softwareinblue",))
    with pytest.raises(bc.BufferRefused, match="raw URL not allowed"):
        bc.validate_public_text("Clip 1 text https://example.org/nope\n" + STANDARD_FOOTER, field="t",
                                allowed_links=allowed, handles=("softwareinblue",))


def test_the_publish_dry_run_with_the_standard_footer_is_not_refused(world):
    """Why: the footer is in every clip post. A dry run that refuses it shows the owner a failure a live run would
    also hit (the check ran in the live path only before)."""
    set_yaml(world, lambda m: m["templates"].__setitem__("footer", STANDARD_FOOTER))
    r = run(*CLIP_SOCIAL)
    assert r.exit_code == 0, r.output
    assert world.fake.tool_calls("create_post") == [] and world.fake_b.tool_calls("create_post") == []


# ---- round 3 (owner decision): clips go to the SIB company page only, never the personal profile ----------------

def test_the_clip_channels_never_include_the_personal_profile():
    """Why (owner decision): a clip goes to the SIB company page. The personal profile is posted by hand, so no clip
    command may list it, by default or by name."""
    from scripts.podcast_lib.commands import publish_clip_socials as pcs
    from scripts.podcast_lib.commands import topup_clip_socials as tcs
    assert "linkedin_profile" not in pcs.CHANNELS and "linkedin_profile" not in tcs.CHANNELS
    assert "linkedin_page" in pcs.CHANNELS


def test_a_clip_post_never_targets_the_personal_profile_even_when_it_is_connected(world):
    """Why: the profile is connected in this account. A clip must still go only to the company page."""
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 0, r.output
    targets = {p["channelId"] for p in world.fake.tool_calls("create_post")}
    assert CH_PAGE in targets and CH_CHAD not in targets


def test_with_only_the_personal_profile_connected_the_clip_is_refused_not_sent_there(world):
    """Why: when the company page is not connected, the clip must not fall back to the personal profile. The run
    refuses and names the page; the profile's id never appears in the output."""
    from tests.buffer_fakes import CHANNELS as ACCOUNT_A_CHANNELS
    world.fake.channels = [dict(c) for c in ACCOUNT_A_CHANNELS if c["id"] == CH_CHAD]
    person(world)
    r = run(*CLIP_SOCIAL, "--post")
    assert r.exit_code == 1, r.output  # account b still posts X and Instagram, so something was created: exit 1
    assert world.fake.tool_calls("create_post") == []  # nothing on account a, the profile's account
    assert len(world.fake_b.tool_calls("create_post")) == 4
    assert "LinkedIn page softwareinblue is not connected" in r.output
    assert CH_CHAD not in r.output and "linkedin_profile" not in r.output


def test_the_personal_profile_cannot_be_asked_for_by_name_on_a_clip(world):
    """Why: --channels linkedin_profile on a clip command is refused with the allowed list, not sent."""
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--channels", "linkedin_profile")
    assert r.exit_code == 2, r.output
    assert world.fake.tool_calls("create_post") == []
    assert "--channels must be a comma list" in r.output


# ---- the quote gate: no quote or no cards, no post ------------------------------------------------

@pytest.mark.quote_gate
@pytest.mark.parametrize("argv", [CLIP_SOCIAL, CLIP_YT])
def test_a_clip_without_cards_is_refused_before_anything_is_planned(world, argv):
    """Why: the owner wants a quote picked out before a clip is published; nothing may be shared on Drive first."""
    r = run(*argv, "--post")
    assert r.exit_code == 2 and "quote card missing" in r.output and "thumbnail-youtube-1920x1080-blue.png" in r.output
    assert world.gws.calls == [] and world.fake.tool_calls("create_post") == []


@pytest.mark.quote_gate
@pytest.mark.parametrize("argv", [CLIP_SOCIAL, CLIP_YT, ["top-up-clip-socials", "46", "--start", "2031-01-06"]])
def test_the_publish_commands_have_no_quote_gate_override(world, argv):
    """Why: owner decision, a clip that fails the gate cannot be posted through these commands at all. This turns red
    if a command starts passing overridable=True or grows the flag."""
    helped = run(argv[0], "--help")
    assert "--allow-missing-quote" not in helped.output
    r = run(*argv, "--post")
    assert r.exit_code == 2 and "no override" in r.output and "--allow-missing-quote" not in r.output
