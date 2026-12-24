"""sync-thumbnails: a clip card that changes in the repo after the video was uploaded must reach YouTube by itself.

Why each test exists is in its docstring or name. The Studio side (`ys.replace_thumbnails`) is replaced by a fake that
calls the same before/after hooks the real one does; its own behaviour is tested in test_youtube_thumb_replace_page.py.
"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from scripts.podcast_lib import youtube_clips as clips
from scripts.podcast_lib import youtube_studio as ys
from tests.test_youtube_clips import env, run as upload_run, write_known  # noqa: F401  (env is a fixture)
from tests.thumbs import png_bytes

V14, H14, V15, H15 = "AAAAAAAAAAA", "BBBBBBBBBBB", "sxS4m9JAyZY", "yH0cFRw0Y-M"


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def card_dir(env, clip: int):
    d = env.repo / f"hugosite/static/img/episode/Episode42/Clip{clip}/d2"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def sync(env, monkeypatch):
    d = card_dir(env, 15)
    env.card15_v, env.card15_h = d / "short-tiktok-1080x1920-blue.png", d / "thumbnail-youtube-1920x1080-blue.png"
    env.card15_v.write_bytes(png_bytes(1080, 1920, 700))
    env.card15_h.write_bytes(png_bytes(1920, 1080, 800))
    env.replaced, env.replace_error, env.refuse_before = [], None, {}

    def replace_thumbnails(jobs, *, channel, before=None, after=None, launch=None, headed=False):
        for job in jobs:
            env.replaced.append(job)
            if job.key in env.refuse_before:  # refused on its page before `before` runs (e.g. not Scheduled)
                raise env.refuse_before[job.key]
            if before:
                before(job)
            if env.replace_error:
                raise env.replace_error
            if after:
                after(job, "6b180d60")
    monkeypatch.setattr(ys, "replace_thumbnails", replace_thumbnails)
    monkeypatch.delenv(clips.MAX_THUMB_CHANGES_ENV, raising=False)
    return env


def seed(env, key="E42/C14/V", vid=V14, status="scheduled", digest="__card__", **extra):
    """A ledger entry as the uploader leaves it. digest '__card__' = the hash of the card as it is now (in sync)."""
    ep, clip, o = key.split("/")
    card = clips.thumbnail_relpath(int(ep[1:]), int(clip[1:]), o)
    if digest == "__card__":
        digest = sha(env.repo / card)
    ledger = clips.Ledger()
    ledger.reserve(key, {"title": "t", "orientation": o})
    fields = {"status": status, "video_id": vid, **extra}
    if digest is not None:
        fields["thumbnail_sha256"] = digest
    ledger.update(key, **fields)


def sync_cmd(*extra):
    return ys.main(["sync-thumbnails", *extra])


# ---------------------------------------------------------------------------
# The ledger records what was uploaded
# ---------------------------------------------------------------------------

def test_an_upload_records_the_sha256_of_the_thumbnail_file_it_sent(env):
    """Why: without the hash of what YouTube was given, a later card change cannot be told from no change."""
    assert upload_run(env) == 0
    entry = clips.Ledger().get("E42/C14/V")
    assert entry["thumbnail_sha256"] == sha(env.card_v)


# ---------------------------------------------------------------------------
# Drift detection and replacement
# ---------------------------------------------------------------------------

def test_a_card_changed_after_upload_is_replaced_on_youtube_and_the_new_hash_recorded(sync):
    seed(sync)
    old = sha(sync.card_v)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))  # PR #93 style: the card in the repo is replaced
    assert sync_cmd() == 0
    assert [(j.key, j.video_id, j.thumbnail) for j in sync.replaced] == [("E42/C14/V", V14, sync.card_v.resolve())]
    entry = clips.Ledger().get("E42/C14/V")
    assert entry["thumbnail_sha256"] == sha(sync.card_v) != old


def test_the_hash_is_recorded_only_after_the_change_was_verified(sync, capsys):
    """Why: a recorded hash that YouTube never received would hide the stale thumbnail forever."""
    seed(sync)
    old = sha(sync.card_v)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.replace_error = ys.StudioError("thumbnail", "the thumbnail image did not change")
    assert sync_cmd() == 1
    entry = clips.Ledger().get("E42/C14/V")
    assert entry["thumbnail_sha256"] == old  # still the old hash: the next run tries again
    assert entry["thumbnail_sync_state"] == "failed"
    assert "did not change" in capsys.readouterr().err


def test_an_attempt_is_written_as_pending_before_anything_is_clicked(sync):
    """Why: crash safety and the per-day cap both need the attempt on disk before Studio is touched."""
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    seen = {}
    orig = ys.replace_thumbnails

    def spy(jobs, *, channel, before=None, after=None, **kw):
        def b(job):
            before(job)
            seen["entry"] = clips.Ledger().get(job.key)
        return orig(jobs, channel=channel, before=b, after=after, **kw)
    ys.replace_thumbnails = spy
    try:
        assert sync_cmd() == 0
    finally:
        ys.replace_thumbnails = orig
    assert seen["entry"]["thumbnail_sync_state"] == "pending"
    assert seen["entry"]["thumbnail_sync_target"] == sha(sync.card_v)


def test_a_crash_mid_replacement_leaves_pending_and_the_old_hash_and_the_rerun_finishes(sync):
    seed(sync)
    old = sha(sync.card_v)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.replace_error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        sync_cmd()
    entry = clips.Ledger().get("E42/C14/V")
    assert entry["thumbnail_sha256"] == old and entry["thumbnail_sync_state"] == "pending"
    sync.replace_error = None
    assert sync_cmd() == 0
    assert clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] == sha(sync.card_v)


def test_a_second_run_changes_nothing_and_does_not_log_in(sync):
    """Why: idempotent. A synced card must cost no browser, no login and no Studio daily-limit quota."""
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0
    n, logins = len(sync.replaced), sync.calls["login"]
    assert sync_cmd() == 0
    assert len(sync.replaced) == n and sync.calls["login"] == logins


def test_a_card_that_did_not_change_is_left_alone(sync):
    seed(sync)
    assert sync_cmd() == 0
    assert sync.replaced == [] and sync.calls["login"] == 0


def test_no_yes_flag_and_no_terminal_approval_is_needed(sync):
    """Why: the owner wants this automatic; only uploads of NEW videos are gated."""
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0
    assert sync.calls["gate"] == []


def test_dry_run_lists_the_drift_and_opens_nothing(sync, capsys):
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    before = json.loads(clips.Ledger().path.read_text())
    assert sync_cmd("--dry-run") == 0
    out = capsys.readouterr().out
    assert "E42/C14/V" in out and "stale" in out and V14 in out
    assert sync.replaced == [] and sync.calls["login"] == 0
    assert json.loads(clips.Ledger().path.read_text()) == before


@pytest.mark.parametrize("status", ["private", "unknown", "pending"])
def test_a_video_that_is_not_scheduled_or_public_is_never_touched(sync, status, capsys):
    seed(sync, status=status)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0
    assert sync.replaced == []
    assert "E42/C14/V" in capsys.readouterr().out


def test_a_test_upload_is_never_synced(sync):
    seed(sync, key="E42/C14/V#test", status="scheduled")
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0 and sync.replaced == []


def test_the_episode_option_limits_the_run(sync):
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    assert sync_cmd("--episode", "41") == 0 and sync.replaced == []
    assert sync_cmd("--episode", "42") == 0
    assert {j.key for j in sync.replaced} == {"E42/C14/V", "E42/C15/V"}


def test_a_signed_out_browser_replaces_nothing_and_records_nothing(sync, capsys):
    seed(sync)
    old = sha(sync.card_v)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.login_code = ys.EXIT_NOT_SIGNED_IN
    assert sync_cmd() == ys.EXIT_NOT_SIGNED_IN
    assert sync.replaced == [] and clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] == old


# ---------------------------------------------------------------------------
# Per-day cap
# ---------------------------------------------------------------------------

def test_the_per_day_cap_defers_the_rest_to_the_next_day(sync, monkeypatch, capsys):
    """Why: Studio has a daily custom-thumbnail limit; a long list must not burn it all or fail halfway."""
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    monkeypatch.setenv(clips.MAX_THUMB_CHANGES_ENV, "1")
    assert sync_cmd() == 0
    assert len(sync.replaced) == 1
    assert "deferred" in capsys.readouterr().out
    assert sync_cmd() == 0  # same day: the cap is spent, the other card waits
    assert len(sync.replaced) == 1


def test_a_failed_attempt_counts_toward_the_cap(sync, monkeypatch):
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    monkeypatch.setenv(clips.MAX_THUMB_CHANGES_ENV, "1")
    sync.replace_error = ys.StudioError("thumbnail", "boom")
    assert sync_cmd() == 1
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    sync.replace_error = None
    assert sync_cmd() == 0
    assert [j.key for j in sync.replaced] == ["E42/C14/V"]  # the retry of C14 is the same key; C15 is over the cap


def test_the_cap_must_be_a_whole_number(sync, monkeypatch, capsys):
    monkeypatch.setenv(clips.MAX_THUMB_CHANGES_ENV, "zero")
    assert sync_cmd() == 2


# ---------------------------------------------------------------------------
# Videos with no recorded hash: never guessed
# ---------------------------------------------------------------------------

def test_a_ledger_entry_from_before_this_feature_is_listed_as_unknown_not_replaced(sync, capsys):
    """Why: we cannot know what was uploaded. Replacing blindly could re-upload an identical card and burn the quota;
    adopting the current card as 'uploaded' could hide a stale thumbnail."""
    seed(sync, digest=None)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0
    out = capsys.readouterr().out
    assert "unknown" in out and "E42/C14/V" in out
    assert sync.replaced == [] and "thumbnail_sha256" not in clips.Ledger().get("E42/C14/V")


def test_a_known_video_with_no_hash_is_unknown(sync, capsys):
    write_known(sync.cfg, {"E42/C15/V": V15})
    assert sync_cmd() == 0
    assert "unknown" in capsys.readouterr().out and sync.replaced == []


def test_there_is_no_option_that_adopts_the_current_card_as_uploaded(sync, capsys):
    with pytest.raises(SystemExit):
        sync_cmd("--adopt-current")


def test_baseline_lists_the_unknown_videos_and_the_exact_commands_and_writes_nothing(sync, capsys):
    write_known(sync.cfg, {"E42/C15/V": V15})
    seed(sync, digest=None)
    before = json.loads(clips.Ledger().path.read_text())
    assert sync_cmd("--baseline") == 0
    out = capsys.readouterr().out
    assert "E42/C14/V" in out and "E42/C15/V" in out and "thumbnail-mark-synced" in out
    assert sync.replaced == [] and sync.calls["login"] == 0
    assert json.loads(clips.Ledger().path.read_text()) == before


def test_mark_synced_is_the_one_time_documented_entry_for_a_known_video(sync):
    """E42 C15 was replaced by hand with the one-off script, so its hash is entered once, explicitly."""
    write_known(sync.cfg, {"E42/C15/V": V15, "E42/C15/H": H15})
    digest = sha(sync.card15_v)
    assert sync_cmd_mark("E42/C15/V", digest) == 0
    assert sync_cmd() == 0 and sync.replaced == []  # recorded and equal: in sync
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 5))  # a later card change now reaches YouTube
    assert sync_cmd() == 0
    assert [j.video_id for j in sync.replaced] == [V15]
    sidecar = clips.Ledger(sync.cfg / clips.THUMB_STATE_NAME).get("E42/C15/V")
    assert sidecar["thumbnail_sha256"] == sha(sync.card15_v) and sidecar["video_id"] == V15


def sync_cmd_mark(key, digest):
    return ys.main(["thumbnail-mark-synced", "--key", key, "--sha256", digest])


@pytest.mark.parametrize("key,digest,why", [
    ("E42/C15/V", "xyz", "64"), ("E42/C99/V", "a" * 64, "no video"), ("bogus", "a" * 64, "key")])
def test_mark_synced_refuses_a_bad_hash_an_unknown_video_or_a_bad_key(sync, capsys, key, digest, why):
    write_known(sync.cfg, {"E42/C15/V": V15})
    assert sync_cmd_mark(key, digest) == 2
    assert not os.path.exists(sync.cfg / clips.THUMB_STATE_NAME)


def test_mark_synced_updates_the_ledger_entry_when_the_clip_has_one(sync):
    seed(sync, digest=None)
    digest = sha(sync.card_v)
    assert sync_cmd_mark("E42/C14/V", digest) == 0
    assert clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] == digest


# ---------------------------------------------------------------------------
# Review round 1 (PR #95): the quote gate, unusable cards, mark-synced guards, failure on the right job
# ---------------------------------------------------------------------------

def write_metadata(env, clip_numbers=(14, 15), quote="Cameras will not solve it"):
    d = env.repo / "episodes/Episode42"
    d.mkdir(parents=True, exist_ok=True)
    rows = "".join(f"  - number: {n}\n    overlay_text: {quote!r}\n" for n in clip_numbers)
    (d / "SIB_E42_metadata.yaml").write_text("clips:\n" + rows)


@pytest.mark.quote_gate
def test_a_stale_card_whose_clip_passes_the_quote_gate_is_replaced(sync):
    """Why: the gate must not block a clip that has an approved quote and both cards."""
    write_metadata(sync)
    seed(sync)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    assert sync_cmd() == 0
    assert [j.key for j in sync.replaced] == ["E42/C14/V"]


@pytest.mark.quote_gate
def test_a_stale_card_of_a_clip_without_an_approved_quote_is_skipped_with_the_reason_and_the_run_continues(sync, capsys):
    """Why: upload-clip refuses a clip with no approved quote (S1); a card that changed since must not reach the live
    channel through sync-thumbnails either, and one ungated clip must not stop the other clips."""
    write_metadata(sync, clip_numbers=(15,))  # clip 14 has no quote in the metadata
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    assert sync_cmd() == 0
    out = capsys.readouterr().out
    assert [j.key for j in sync.replaced] == ["E42/C15/V"]
    assert "skipped E42/C14/V" in out and "quote" in out
    assert clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] != sha(sync.card_v)  # not recorded as synced


@pytest.mark.quote_gate
def test_a_stale_card_that_is_not_a_png_is_skipped_by_the_gate(sync, capsys):
    write_metadata(sync)
    seed(sync)
    sync.card_v.write_bytes(b"not a png at all")
    assert sync_cmd() == 0
    assert sync.replaced == [] and "skipped E42/C14/V" in capsys.readouterr().out


def test_a_symlinked_card_is_skipped_with_a_reason_and_the_other_rows_still_sync(sync, tmp_path, capsys):
    """Why: a symlink could point the live thumbnail at any file; it is skipped, never followed, never fatal."""
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    target = tmp_path / "elsewhere.png"
    target.write_bytes(png_bytes(1080, 1920, 1))
    sync.card_v.unlink()
    sync.card_v.symlink_to(target)
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    assert sync_cmd() == 0
    out = capsys.readouterr().out
    assert [j.key for j in sync.replaced] == ["E42/C15/V"]
    assert "E42/C14/V" in out and "skip" in out and "card" in out


def test_an_empty_card_is_skipped_with_a_reason_and_the_other_rows_still_sync(sync, capsys):
    """Why: an empty file made replace_thumbnails raise SpecError and abort the whole run."""
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card_v.write_bytes(b"")
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    assert sync_cmd() == 0
    assert [j.key for j in sync.replaced] == ["E42/C15/V"]
    assert "E42/C14/V" in capsys.readouterr().out


def test_a_card_in_a_symlinked_directory_is_skipped(sync, tmp_path, capsys):
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    real = tmp_path / "real_d2"
    sync.card_dir14 = sync.card_v.parent
    sync.card_v.parent.rename(real)
    sync.card_dir14.symlink_to(real)
    (real / "short-tiktok-1080x1920-blue.png").write_bytes(png_bytes(1080, 1920, 999))
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    assert sync_cmd() == 0
    assert [j.key for j in sync.replaced] == ["E42/C15/V"]
    assert "E42/C14/V" in capsys.readouterr().out


def test_mark_synced_refuses_to_overwrite_a_recorded_hash_without_force_and_says_old_and_new(sync, capsys):
    """Why: a silently replaced hash can hide real drift (S3)."""
    seed(sync)
    old = clips.Ledger().get("E42/C14/V")["thumbnail_sha256"]
    new = "b" * 64
    assert sync_cmd_mark("E42/C14/V", new) == 2
    err = capsys.readouterr().err
    assert old in err and new in err and "--force" in err
    assert clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] == old


def test_mark_synced_with_force_overwrites_and_prints_old_and_new(sync, capsys):
    seed(sync)
    old = clips.Ledger().get("E42/C14/V")["thumbnail_sha256"]
    new = "b" * 64
    assert ys.main(["thumbnail-mark-synced", "--key", "E42/C14/V", "--sha256", new, "--force"]) == 0
    out = capsys.readouterr().out
    assert old in out and new in out
    assert clips.Ledger().get("E42/C14/V")["thumbnail_sha256"] == new


@pytest.mark.parametrize("status", ["private", "unknown", "pending"])
def test_mark_synced_refuses_a_video_that_is_not_scheduled_or_public(sync, status):
    seed(sync, status=status, digest=None)
    assert sync_cmd_mark("E42/C14/V", "c" * 64) == 2
    assert "thumbnail_sha256" not in clips.Ledger().get("E42/C14/V")


def test_mark_synced_refuses_to_overwrite_a_sidecar_hash_without_force(sync):
    write_known(sync.cfg, {"E42/C15/V": V15})
    assert sync_cmd_mark("E42/C15/V", "a" * 64) == 0
    assert sync_cmd_mark("E42/C15/V", "d" * 64) == 2
    assert clips.Ledger(sync.cfg / clips.THUMB_STATE_NAME).get("E42/C15/V")["thumbnail_sha256"] == "a" * 64


def test_a_job_refused_before_its_attempt_began_is_failed_not_the_previous_successful_job(sync):
    """Why: the handler used the key of the last job that reached before(), so job 2's refusal marked job 1 failed
    and left job 2 with no record (C1)."""
    seed(sync)
    seed(sync, key="E42/C15/V", vid=V15)
    sync.card_v.write_bytes(png_bytes(1080, 1920, 999))
    sync.card15_v.write_bytes(png_bytes(1080, 1920, 998))
    sync.refuse_before["E42/C15/V"] = ys.StudioError("open-video", "video is shown as Private")
    assert sync_cmd() == 1
    first, second = clips.Ledger().get("E42/C14/V"), clips.Ledger().get("E42/C15/V")
    assert first["thumbnail_sync_state"] == "done" and first["thumbnail_sha256"] == sha(sync.card_v)
    assert second["thumbnail_sync_state"] == "failed" and "Private" in second["thumbnail_sync_detail"]
