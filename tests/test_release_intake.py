from __future__ import annotations

import copy
import os
import stat

import pytest
import yaml
from PIL import Image

from scripts.podcast_lib.release import intake
from scripts.podcast_lib.release.context import RunResult
from scripts.podcast_lib.release.intake import IntakeError, answer, checklist, missing_for
from tests.release_fakes import META, FakeIO, new_state, write_meta


@pytest.fixture
def io(tmp_path, monkeypatch):
    for name in intake.ENV_SPOTIFY:
        monkeypatch.delenv(name, raising=False)
    return FakeIO(tmp_path)


def _rows(io, state, **kw):
    return {r["key"]: r for r in checklist(io.ctx, state, **kw)}


def _meta(io):
    return yaml.safe_load((io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text())


def test_new_episode_lists_every_required_input_as_missing(io):
    state = new_state(io)
    rows = _rows(io, state)
    for key in ("episode_folder", "guest_full_name", "guest_title", "guest_company", "guest_short_title",
                "guest_slug", "guest_linkedin", "guest_photo", "guest_bio", "hosts", "posting_date",
                "publish_at", "youtube_publish_at", "tagline", "tagline_highlight", "drive_folder_id",
                "clips_sheet_id", "youtube_title", "youtube_description", "youtube_tags",
                "youtube_visibility", "show_notes_confirmed", "youtube_links_confirmed"):
        assert rows[key]["status"] == "missing", key
        assert rows[key]["prompt"] and rows[key]["store"], key


def test_nothing_already_stored_is_asked_again(io):
    write_meta(io)
    rows = _rows(io, new_state(io))
    for key in ("guest_full_name", "guest_slug", "guest_linkedin", "guest_bio", "hosts", "posting_date",
                "tagline", "tagline_highlight", "youtube_title", "youtube_description", "youtube_tags"):
        assert rows[key]["status"] == "ok", key
    assert rows["hosts"]["current"] == "Chad Tindel, Steve Mayzak"


def test_defaults_are_offered_for_unanswered_items(io):
    meta = copy.deepcopy(META)
    del meta["episode"]["guest"]["slug"], meta["episode"]["hosts"]
    write_meta(io, meta)
    rows = _rows(io, new_state(io))
    assert rows["guest_slug"]["suggested"] == "jennywhite"
    assert rows["hosts"]["suggested"] == "Chad Tindel, Steve Mayzak"
    assert rows["youtube_visibility"]["suggested"] == "public"


def test_missing_for_maps_open_items_to_the_steps_they_block(io):
    state = new_state(io)
    rows = checklist(io.ctx, state)
    assert "guest_bio" in missing_for(rows, "guest_page")
    assert "publish_at" in missing_for(rows, "spotify_publish")
    assert "go_site_deploy" not in rows          # nothing to approve until the page and the feed are done
    assert missing_for(rows, "wait_amplify_build") == []


@pytest.mark.parametrize("key,bad,good", [
    ("guest_slug", "Jenny White", "jennywhite"),
    ("guest_linkedin", "linkedin.com/jenny", "https://www.linkedin.com/in/jenny-whitetv/"),
    ("posting_date", "12/08/2026", "2026-12-08"),
    ("publish_at", "2020-01-01T10:00", "2027-01-01T10:00"),
    ("publish_at", "now", "2027-01-01T10:00"),
    ("youtube_publish_at", "soon", "now"),
    ("youtube_visibility", "hidden", "unlisted"),
    ("youtube_title", "x" * 101, "Episode 46 | Jenny White | CRO at Televerde"),
    ("guest_bio", "too short", "Jenny White has led revenue teams for twenty years at Televerde."),
    ("tagline_highlight", "robots", "human"),
    ("hosts", " , ", "Chad Tindel, Steve Mayzak"),
])
def test_validators_reject_bad_input_before_anything_is_saved(io, key, bad, good):
    write_meta(io)
    state = new_state(io)
    before = (io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text()
    with pytest.raises(IntakeError):
        answer(io.ctx, state, key, bad)
    assert (io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text() == before
    answer(io.ctx, state, key, good)
    assert _rows(io, state)[key]["status"] == "ok"


def test_answers_are_written_by_code_to_the_yaml_key_named_in_store(io):
    state = new_state(io)
    answer(io.ctx, state, "guest_full_name", "Jenny White")
    answer(io.ctx, state, "hosts", "Chad Tindel, Steve Mayzak")
    meta = _meta(io)
    assert meta["episode"]["guest"]["full_name"] == "Jenny White"
    assert meta["episode"]["hosts"] == ["Chad Tindel", "Steve Mayzak"]
    assert meta["episode"]["number"] == 46


def test_fact_and_go_answers_do_not_rewrite_the_yaml(io, monkeypatch):
    path = write_meta(io)
    path.write_text("# hand comment\n" + path.read_text())
    state = new_state(io, done=("thumbnails",), youtube_publish_at="now", youtube_links_confirmed="yes")
    answer(io.ctx, state, "youtube_visibility", "public")
    answer(io.ctx, state, "go_youtube_publish", "yes")
    assert path.read_text().startswith("# hand comment")
    assert state.has_go("youtube_publish") and state.facts["youtube_visibility"] == "public"


def test_go_needs_an_explicit_yes(io):
    state = new_state(io)
    with pytest.raises(IntakeError):
        answer(io.ctx, state, "go_youtube_publish", "ok I guess")
    assert not state.has_go("youtube_publish")


def test_answer_reports_whether_a_default_was_corrected(io):
    state = new_state(io)
    assert answer(io.ctx, state, "youtube_visibility", "public")["changed_default"] is False
    res = answer(io.ctx, state, "youtube_visibility", "unlisted")
    assert res["had_default"] and res["changed_default"]


def test_episode_folder_needs_exactly_one_final_mp4_and_a_duration(io, tmp_path):
    state = new_state(io)
    folder = tmp_path / "Episode46"
    folder.mkdir()
    with pytest.raises(IntakeError, match="Final"):
        answer(io.ctx, state, "episode_folder", str(folder))
    (folder / "SIB_E46_Final.mp4").write_bytes(b"x")
    io.run_results["ffprobe"] = RunResult(1, "", "moov atom not found")
    with pytest.raises(IntakeError, match="ffprobe"):
        answer(io.ctx, state, "episode_folder", str(folder))
    io.run_results["ffprobe"] = RunResult(0, "3608.7\n", "")
    answer(io.ctx, state, "episode_folder", str(folder))
    assert state.facts["episode_folder"] == str(folder.resolve())
    assert _meta(io)["episode"]["duration"] == "1:00:09"
    with pytest.raises(IntakeError, match="absolute"):
        answer(io.ctx, state, "episode_folder", "Episode46")
    (folder / "SIB_E46_Final_v2.mp4").write_bytes(b"x")
    with pytest.raises(IntakeError, match="Multiple"):
        answer(io.ctx, state, "episode_folder", str(folder))


def test_stored_folder_that_vanished_is_reported_invalid(io, tmp_path):
    state = new_state(io, episode_folder=str(tmp_path / "gone"))
    assert _rows(io, state)["episode_folder"]["status"] == "invalid"


def test_guest_photo_must_be_a_big_enough_image_and_is_copied_under_the_slug(io, tmp_path):
    write_meta(io)
    state = new_state(io)
    small, big, fake = tmp_path / "s.png", tmp_path / "Jenny.PNG", tmp_path / "f.png"
    Image.new("RGB", (400, 400)).save(small)
    Image.new("RGB", (1000, 900)).save(big, "PNG")
    fake.write_text("not an image")
    for bad, why in ((small, "at least 800"), (fake, "not an image"), (tmp_path / "nope.png", "not found")):
        with pytest.raises(IntakeError, match=why):
            answer(io.ctx, state, "guest_photo", str(bad))
    answer(io.ctx, state, "guest_photo", str(big))
    assert (io.repo / "hugosite/static/img/guest/jennywhite.png").exists()
    assert _meta(io)["episode"]["guest"]["headshot_original"] == "hugosite/static/img/guest/jennywhite.png"


def test_bio_draft_request_becomes_a_task_then_requires_the_users_review(io):
    meta = copy.deepcopy(META)
    del meta["episode"]["guest"]["bio"]
    write_meta(io, meta)
    state = new_state(io)
    answer(io.ctx, state, "guest_bio", "draft")
    rows = _rows(io, state)
    assert rows["guest_bio"]["status"] == "task"            # not asked again, but guest_page stays blocked
    assert "guest_bio_review" not in rows
    answer(io.ctx, state, "guest_bio", "Jenny White has led revenue teams for twenty years at Televerde.")
    rows = _rows(io, state)
    assert rows["guest_bio"]["status"] == "ok" and rows["guest_bio_review"]["status"] == "missing"
    assert "guest_bio_review" in missing_for(list(rows.values()), "guest_page")
    answer(io.ctx, state, "guest_bio_review", "yes")
    assert "guest_bio_review" not in _rows(io, state)


def test_show_notes_gate_cannot_be_confirmed_while_notes_are_empty(io):
    meta = copy.deepcopy(META)
    meta["episode"]["show_notes"] = []
    write_meta(io, meta)
    state = new_state(io)
    with pytest.raises(IntakeError, match="destructive"):
        answer(io.ctx, state, "show_notes_confirmed", "yes")
    answer(io.ctx, state, "show_notes_confirmed", "none")
    assert state.facts["show_notes_confirmed"] == "none"


def test_tagline_candidates_are_offered_as_options(io):
    state = new_state(io)
    answer(io.ctx, state, "tagline_candidates", "Sell like a human|Trust beats tech|People buy from people|4th")
    assert _rows(io, state)["tagline"]["options"] == ["Sell like a human", "Trust beats tech", "People buy from people"]


def test_env_check_reports_names_only_never_values(io):
    env = io.repo / "scripts" / "podcast_lib"
    env.mkdir(parents=True)
    (env / ".env").write_text("SPOTIFY_EMAIL='a@b.c'\n")
    rows = _rows(io, new_state(io))
    assert "SPOTIFY_PASSWORD" in rows["env_spotify"]["error"] and "SPOTIFY_EMAIL" not in rows["env_spotify"]["error"]
    assert "secret-host" not in str(rows) and "a@b.c" not in str(rows)


def test_spotify_2fa_item_appears_only_when_it_was_requested(io):
    state = new_state(io)
    assert "spotify_2fa_code" not in _rows(io, state)
    state.facts["spotify_2fa_requested"] = True
    assert _rows(io, state)["spotify_2fa_code"]["status"] == "missing"


def test_clip_files_are_only_checked_in_clips_scope_and_name_what_is_missing(io, tmp_path):
    meta = copy.deepcopy(META)
    meta["clips"] = [{"number": 1}]
    write_meta(io, meta)
    folder = tmp_path / "Episode46"
    folder.mkdir()
    (folder / "SIB_E46_clip1H.mp4").write_bytes(b"x")
    state = new_state(io, episode_folder=str(folder))
    assert "clip_files" not in _rows(io, state)
    row = _rows(io, state, scope="clips")["clip_files"]
    assert row["status"] == "invalid" and "SIB_E46_clip1V" in row["error"]  # the name, any video extension


def test_unknown_key_and_check_keys_cannot_be_answered(io):
    for key in ("nope", "env_buffer"):
        with pytest.raises(IntakeError):
            answer(io.ctx, new_state(io), key, "x")


def test_a_go_item_is_not_asked_until_the_steps_it_waits_on_are_done(io):
    """Why (N6): an approval given early binds to files and pages that are still going to change."""
    state = new_state(io)
    rows = _rows(io, state)
    assert not any(k.startswith("go_") for k in rows)
    state = new_state(io, done=("thumbnails",))
    rows = _rows(io, state)
    assert rows["go_youtube_publish"]["status"] == "missing" and rows["go_spotify_publish"]["status"] == "missing"
    assert "go_site_deploy" not in rows


def test_youtube_login_check_names_the_login_command_when_it_fails(io):
    state = new_state(io, done=("thumbnails",))
    cmd = "python3 -m scripts.podcast_lib.youtube_studio login"
    io.run_results["youtube_studio check-login"] = RunResult(75, "", "not signed in")
    row = _rows(io, state)["youtube_logged_in"]
    assert row["status"] == "invalid" and cmd in row["error"]
    io.run_results["youtube_studio check-login"] = RunResult(76, "", "")
    assert "SIB_YOUTUBE_CHANNEL" in _rows(io, state)["youtube_logged_in"]["error"]
    io.run_results["youtube_studio check-login"] = RunResult(1, "", "Traceback\nTimeoutError: profile locked")
    row = _rows(io, state)["youtube_logged_in"]
    assert row["status"] == "invalid" and "profile locked" in row["error"] and cmd in row["error"]
    io.run_results["youtube_studio check-login"] = RunResult(0, "", "")
    assert _rows(io, state)["youtube_logged_in"]["status"] == "ok"


def test_the_youtube_login_gate_stops_a_go_until_the_sign_in_is_fixed(io):
    state = new_state(io, done=("thumbnails",))
    io.run_results["youtube_studio check-login"] = RunResult(75, "", "")
    with pytest.raises(IntakeError, match="youtube_logged_in"):
        answer(io.ctx, state, "go_youtube_publish", "yes")
    assert not state.has_go("youtube_publish")


def test_a_passed_login_check_is_reused_for_30_minutes_but_a_failed_one_is_never_cached(io):
    """Why: every advance tick computes the checklist; without the cache that is a headless Studio load per tick."""
    state = new_state(io, done=("thumbnails",))

    def checks() -> int:
        return sum("youtube_studio check-login" in " ".join(a) for a in io.ran)
    _rows(io, state)
    assert checks() == 1
    _rows(io, state)
    assert checks() == 1  # within the TTL: reused
    io.clock.tick(31 * 60)
    _rows(io, state)
    assert checks() == 2  # past the TTL: checked again
    io.run_results["youtube_studio check-login"] = RunResult(75, "", "")
    io.clock.tick(31 * 60)
    assert _rows(io, state)["youtube_logged_in"]["status"] == "invalid"
    assert _rows(io, state)["youtube_logged_in"]["status"] == "invalid"
    assert checks() == 4  # the failure was not cached: each look checks again


def test_the_login_cache_is_private_and_a_planted_symlink_is_not_trusted(io):
    """S-D: the cache is a 0600 file in a 0700 dir, written atomically; a symlink in its place is ignored."""
    import json as _json
    state = new_state(io, done=("thumbnails",))
    _rows(io, state)  # a passing check writes the cache
    cache = io.log_dir / "youtube_login_ok.json"
    assert stat.S_IMODE(os.stat(io.log_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(cache).st_mode) == 0o600
    assert not (io.log_dir / "youtube_login_ok.json.tmp").exists()  # the temp file was renamed over the cache
    cache.unlink()
    real = io.log_dir.parent / "elsewhere.json"
    real.write_text(_json.dumps({"at": io.ctx.now().isoformat()}))
    cache.symlink_to(real)
    before = sum("youtube_studio check-login" in " ".join(a) for a in io.ran)
    _rows(io, state)
    assert sum("youtube_studio check-login" in " ".join(a) for a in io.ran) == before + 1


def test_once_the_publish_has_started_the_login_check_is_not_run_again(io):
    """W2: the start was already approved; a second headless Studio load would only compete with it."""
    state = new_state(io, done=("thumbnails",))
    state.step("youtube_publish")["pid"] = 4242
    before = sum("youtube_studio check-login" in " ".join(a) for a in io.ran)
    assert _rows(io, state)["youtube_logged_in"]["status"] != "invalid"
    assert sum("youtube_studio check-login" in " ".join(a) for a in io.ran) == before


def test_links_mentioned_are_asked_never_guessed_and_none_is_a_valid_answer(io):
    """Why: the owner supplies the links of an episode; an empty list is an answer (omit the block), not a gap."""
    import copy
    from tests.release_fakes import META
    meta = copy.deepcopy(META)
    meta["episode"]["links_mentioned"] = []
    write_meta(io, meta)
    state = new_state(io)
    assert _rows(io, state)["youtube_links_confirmed"]["status"] == "missing"
    with pytest.raises(IntakeError):
        answer(io.ctx, state, "youtube_links_confirmed", "yes")  # nothing to confirm: no links in the YAML
    answer(io.ctx, state, "youtube_links_confirmed", "none")
    assert state.facts["youtube_links_confirmed"] == "none"
    assert _rows(io, state)["youtube_links_confirmed"]["status"] == "ok"
