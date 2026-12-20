"""Review round 4 of the second-Buffer-account PR. One test per confirmed finding; each fails before its fix.

Why this matters: these commands publish real posts, so each finding is a way to post twice, post through the wrong
account, skip a limit, or hide a post that exists.

C1  a forced rerun must not create a post when the marker's text or due date no longer matches (Buffer may hold the old one)
C2  two planned posts that are the same post are refused before anything is created
C3  a planned post whose account disagrees with its channel is refused before the gate or any client
C5  the account's first key name wins, whichever place it is in (a stale legacy variable cannot beat the .env key)
C6  a channel with no limits table is refused, not waved through (YouTube has none by design)
C7  a Buffer node with no id is never recorded as the post id "None"
D4  a link that still holds a <TBD> placeholder counts as missing
D5  a Drive error while planning a top-up is a refusal, not a traceback
S4  a post created before a later post is refused is still reported and logged
S6  a found post with a pending marker names the marker to clear
S10 the unattended log folder, and every folder it creates, is 0700
"""
from __future__ import annotations

import os
import stat

import pytest

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, drive_share, platform_limits
from scripts.podcast_lib import unattended as ua
from scripts.podcast_lib.commands import publish_episode_socials as pes
from tests.test_buffer_commands import CLIP_SOCIAL, person, run, set_yaml, world, yaml_of  # noqa: F401 (world is a fixture)
from tests.test_delta_review_round import log_file, logged  # noqa: F401 (log_file is a fixture)
from tests.test_episode_and_topup_commands import TOPUP, three_clips  # noqa: F401 (three_clips is a fixture)


def test_c1_a_forced_rerun_refuses_when_the_marker_text_no_longer_matches(world):
    """Why: the create may have reached Buffer. If the text was edited since, the lookup by the new text cannot find the
    old post, and --force would create a second one."""
    set_yaml(world, lambda m: m["clips"][0]["links"].update(buffer_pending={
        "linkedin_page_V": {"channel": "x", "text_sha256": "0", "at": "2031-01-01T00:00:00+00:00"}}))
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--force", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 2 and "changed since" in r.output, r.output
    assert world.fake.tool_calls("create_post") == []


def _planned(key="linkedin_page_V", channel_key="linkedin_page", account="a", text="hello", due="2031-01-10T10:00:00-05:00"):
    return bp.Planned(channel_key=channel_key, record_key=key, label=key, channel=None,
                      payload={"text": text, "dueAt": due, "assets": [{"video": {"url": "https://v.example/1"}}]},
                      account=account)


def _never(*a, **k):
    raise AssertionError("no client may be built")


def test_c2_two_identical_planned_posts_are_refused_before_anything_is_created(tmp_path):
    meta = tmp_path / "m.yaml"
    meta.write_text("clips: [{number: 1, links: {}}]\n")
    twins = [_planned("linkedin_page_V"), _planned("linkedin_page_V")]  # the same ledger key planned twice
    with pytest.raises(bp.PublishRefused, match="same post"):
        bp.execute(gate=lambda: None, planned=twins, org_keys=("linkedin_page",), meta_path=meta,
                   locate=bp.clip_locator(1), client_factory=_never)


def test_c3_a_planned_post_with_the_wrong_account_is_refused_before_any_client(tmp_path):
    meta = tmp_path / "m.yaml"
    meta.write_text("clips: [{number: 1, links: {}}]\n")
    wrong = _planned("b_x_V", channel_key="x", account="a")  # X belongs to account b
    with pytest.raises(bp.PublishRefused, match="account"):
        bp.execute_accounts(gate=lambda: None, planned=[wrong], meta_path=meta, locate=bp.clip_locator(1),
                            client_factory=_never)


def test_c5_the_first_key_name_wins_even_when_a_later_name_is_exported(tmp_path, monkeypatch):
    names = bc.key_names("a")
    assert len(names) >= 2
    env = tmp_path / ".env"
    env.write_text(f"{names[0]}=primary-from-file\n")
    os.chmod(env, 0o600)
    for n in names:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv(names[1], "stale-legacy-export")
    assert bc.load_key(env, "a") == "primary-from-file"


def test_c6_a_channel_with_no_limits_table_is_refused_but_youtube_is_not():
    info = clip_files.VideoInfo(1080, 1920, 30.0)
    assert platform_limits.media_reasons("x_typo", info, 1000)
    assert platform_limits.media_reasons("youtube", info, 1000) == []  # no rule by design: Shorts live in clip_files


def test_c7_a_node_without_an_id_is_refused_not_recorded_as_none(tmp_path):
    meta = tmp_path / "m.yaml"
    meta.write_text("clips: [{number: 1, links: {}}]\n")
    p = _planned()
    p.channel = bc.Channel("c1", "name", "Name", "linkedin", "page", False, False)
    with pytest.raises(bp.PublishRefused, match="no id"):
        bp._record_existing(meta, bp.clip_locator(1), p, {"status": "scheduled"})
    assert "None" not in meta.read_text()


def test_d4_a_link_holding_a_tbd_placeholder_is_missing():
    meta = {"episode": {"links": {k: "<TBD: set me>" for k in pes.REQUIRED_LINKS}}}
    assert sorted(pes.missing_links(meta)) == sorted(pes.REQUIRED_LINKS)


def test_d5_a_drive_error_while_planning_a_top_up_is_a_refusal(three_clips, monkeypatch):
    from scripts.podcast_lib.commands import topup_clip_socials as topup

    def boom(*a, **k):
        raise drive_share.DriveError("drive said no")
    monkeypatch.setattr(topup, "clip_work", boom)
    r = run(*TOPUP)
    assert r.exit_code == 2 and "refused" in r.output, r.output
    assert not isinstance(r.exception, drive_share.DriveError)


def test_s4_a_post_created_before_a_later_post_is_refused_is_still_logged(world, log_file):
    """Why: linkedin_page_V was created; then another run recorded linkedin_page_H, so its marker step refuses. The
    first post is on Buffer and must be in the log, and the exit code must say something was created."""
    calls = {"n": 0}

    def reply(args):
        calls["n"] += 1
        set_yaml(world, lambda m: m["clips"][0]["links"].setdefault("buffer", {}).update(
            linkedin_page_H={"post_id": "other-run", "account": "a", "channel": "x", "due_at": "t"}))
        return {"post": {"id": f"{calls['n']:024x}", "status": "scheduled"}}
    world.fake.create_reply = reply
    r = run(*CLIP_SOCIAL, "--unattended", "--post")
    assert r.exit_code == 1, r.output
    assert len(logged(log_file)) == 1


def test_s6_a_found_post_with_a_pending_marker_names_the_marker_to_clear(world):
    from tests.test_buffer_commands import CH_PAGE, _clip_text, _due
    world.fake.posts.append({"id": "p-1", "channelId": CH_PAGE, "text": _clip_text(world), "dueAt": _due(),
                             "status": "scheduled", "assets": []})
    set_yaml(world, lambda m: m["clips"][0]["links"].update(buffer_pending={
        "linkedin_page_V": {"channel": "x", "text_sha256": bp._text_digest(_clip_text(world)), "due_at": _due(),
                            "at": "2031-01-01T00:00:00+00:00"}}))
    person(world)
    r = run(*CLIP_SOCIAL, "--post", "--force", "--variants", "V", "--channels", "linkedin_page")
    assert r.exit_code == 2 and "buffer_pending" in r.output and "linkedin_page_V" in r.output, r.output


def test_s10_every_folder_the_unattended_log_creates_is_0700(tmp_path):
    target = tmp_path / "a" / "b" / "log.jsonl"
    ua.log_entries([{"x": 1}], target)
    for d in (tmp_path / "a", tmp_path / "a" / "b"):
        assert stat.S_IMODE(d.stat().st_mode) == 0o700, d
