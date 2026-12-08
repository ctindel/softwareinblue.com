"""Spotify for Creators episode upload driven by cloakbrowser and the saved profile.

Why these tests exist: the driver can finish a 90-minute upload and then press a button that publishes or
deletes something it must not. Every test pins one guard: what is clicked, what is typed, when it refuses.
The page is a fake (tests/spotify_upload_fakes.py); nothing here touches a browser, Spotify or the network.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import typer
import yaml
from typer.testing import CliRunner

from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.commands import publish_episode_spotify as cmd
from scripts.podcast_lib.release import steps
from tests.spotify_upload_fakes import DRAFT_ID, EP_ID, FakeClock, FakeSpotify

ET = ZoneInfo("America/New_York")
START = datetime(2026, 12, 7, 0, 0, tzinfo=ET)
HTML = "<p>Hook?</p><p>Bio.</p>"
TITLE = "Episode 46 | Jenny White | Strategic Account Director at Televerde"


@pytest.fixture(autouse=True)
def _private_lock(tmp_path, monkeypatch):
    """Never take the real ~/.cloak-profiles lock in tests (another run or a real upload may hold it)."""
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "profile.lock")


def drive(tmp_path, page=None, *, publish_at="default", clock=None, season=1, allow_no_cover=False, resume_id=None,
          allow_no_thumbnail=False, **page_kw):
    clock = clock or FakeClock(START)
    page = page or FakeSpotify(**page_kw)
    if publish_at == "default":
        publish_at = datetime(2026, 12, 7, 10, 0, tzinfo=ET)
    lines: list[str] = []
    video, cover = tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")
    thumb = tmp_path / "t.png"
    thumb.write_bytes(b"t")
    kw = dict(thumbnail=thumb, allow_no_thumbnail=allow_no_thumbnail, title=TITLE, description_html=HTML, number=46, season=season, video=video, cover=cover,
              publish_at=publish_at, now=clock.now, sleep=clock.sleep, log=lines.append,
              stop_dir=tmp_path / "stops", set_description=page.set_description,
              allow_no_cover=allow_no_cover, resume_id=resume_id)
    try:
        result = up.upload_episode(page, **kw)
    except up.Stop as e:
        return page, e, lines
    return page, result, lines


def clicked(page, text):
    return [c for c in page.clicks if c[1] == text]


# ---- the schedule gate -----------------------------------------------------------------

def test_publish_at_without_zone_is_eastern_wall_time():
    # The owner thinks in Eastern; a naive value must not be read as the machine's or UTC.
    assert up.parse_publish_at("2026-12-07T10:00") == datetime(2026, 12, 7, 15, 0, tzinfo=ZoneInfo("UTC"))
    assert up.parse_publish_at("2026-07-07T10:00") == datetime(2026, 7, 7, 14, 0, tzinfo=ZoneInfo("UTC"))  # DST


def test_publish_at_with_an_offset_is_honored():
    assert up.parse_publish_at("2026-12-07T10:00:00+00:00") == datetime(2026, 12, 7, 10, 0, tzinfo=ZoneInfo("UTC"))


def test_gate_refuses_a_time_in_the_past():
    with pytest.raises(up.Stop, match="past"):
        up.check_schedule_gate(START - timedelta(minutes=1), START)


def test_gate_refuses_less_than_ten_minutes_ahead():
    with pytest.raises(up.Stop, match="10 minutes"):
        up.check_schedule_gate(START + timedelta(minutes=9, seconds=59), START)
    up.check_schedule_gate(START + timedelta(minutes=10), START)  # exactly ten is allowed


def test_a_past_time_is_refused_before_any_browser_work(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=START - timedelta(hours=1))
    assert isinstance(err, up.Stop) and page.gotos == [] and page.clicks == []


def test_gate_is_computed_at_the_final_click_not_at_start(tmp_path):
    # 40 polls x 15 s = 10 min of upload; a time 15 min out is fine at start and too soon at the click.
    page, err, _ = drive(tmp_path, publish_at=START + timedelta(minutes=15), upload_polls=40)
    assert isinstance(err, up.Stop) and "10 minutes" in str(err)
    assert not any(sel == up.FINAL_SCHEDULE for sel, _ in page.clicks)
    assert page.submitted is None


# ---- login ------------------------------------------------------------------------------

def test_not_logged_in_stops_before_clicking_and_names_the_login_command(tmp_path):
    page, err, _ = drive(tmp_path, logged_in=False)
    assert isinstance(err, up.NotLoggedIn)
    assert "login" in str(err) and "spotify-creators" in str(err)
    assert page.clicks == [] and page.uploads == []


def test_logged_in_dashboard_is_opened_with_the_saved_show(tmp_path):
    page, _, _ = drive(tmp_path)
    assert page.gotos[0] == f"https://creators.spotify.com/pod/show/{up.SHOW_ID}/episodes"


# ---- the form: one test per step -----------------------------------------------------------

def test_new_episode_link_must_be_unique_among_the_visible_ones(tmp_path):
    page, err, _ = drive(tmp_path, two_new_links=True)
    assert isinstance(err, up.Stop) and "New episode" in str(err) and page.uploads == []


def test_master_video_goes_through_the_file_input(tmp_path):
    page, _, _ = drive(tmp_path)
    assert page.uploads[0] == (up.FILE_INPUT, str(tmp_path / "v.mp4"))


def test_title_episode_number_and_season_are_typed(tmp_path):
    page, _, _ = drive(tmp_path)
    assert page.title.value == TITLE
    assert page.epnum.value == "46"
    assert page.season.value == "1"


def test_season_is_left_alone_when_the_metadata_has_none(tmp_path):
    page, _, _ = drive(tmp_path, season=None)
    assert page.season.value == "1"  # the form default, untouched
    assert not any(sel == up.SEASON for sel, _ in page.clicks)


def test_description_is_set_through_the_editor_helper_and_read_back(tmp_path):
    page, _, _ = drive(tmp_path)
    assert page.desc.value == HTML


def test_description_that_did_not_stick_stops_before_the_final_click(tmp_path):
    page, err, _ = drive(tmp_path, desc_ok=False)
    assert isinstance(err, up.Stop) and "description" in str(err)
    assert page.submitted is None


def test_title_that_did_not_stick_stops_before_the_final_click(tmp_path):
    page, err, _ = drive(tmp_path, mangle_title=True)
    assert isinstance(err, up.Stop) and "title" in str(err)
    assert page.submitted is None


def test_explicit_is_forced_off(tmp_path):
    page, _, _ = drive(tmp_path, explicit=True)
    assert page.explicit_cb.checked is False


def test_explicit_already_off_is_not_toggled(tmp_path):
    page, _, _ = drive(tmp_path)
    assert not any(sel == up.EXPLICIT_LABEL for sel, _ in page.clicks)


def test_cover_is_set_through_the_change_button_file_chooser_and_read_back(tmp_path):
    # Live 2026-12-07: the wizard has no input#show-art-upload; the art has a Change button.
    page, _, _ = drive(tmp_path)
    assert ("filechooser", str(tmp_path / "c.png")) in page.uploads
    assert clicked(page, "Change") and clicked(page, "Save")  # live: the crop dialog says Save, not Finish
    assert page.crop_open is False and page.art_src == "blob:new-art"


def test_cover_without_a_crop_dialog_is_fine_when_the_art_changed(tmp_path):
    page, result, _ = drive(tmp_path, crop_dialog=False)
    assert result["status"] == "success"


def test_missing_change_button_stops_loudly(tmp_path):
    page, err, _ = drive(tmp_path, cover_input=False)
    assert isinstance(err, up.Stop) and "cover" in str(err)
    assert page.submitted is None


def test_art_that_did_not_change_stops(tmp_path):
    page, err, _ = drive(tmp_path, art_changes=False)
    assert isinstance(err, up.Stop) and "cover" in str(err) and page.submitted is None


def test_allow_no_cover_continues_with_a_loud_warning(tmp_path):
    page, result, lines = drive(tmp_path, cover_input=False, allow_no_cover=True, publish_at=None)
    assert result["status"] == "success" and result["cover"] == "NOT SET"
    assert any("COVER NOT SET: set it by hand" in ln for ln in lines)


def test_allow_no_cover_is_not_the_default(tmp_path):
    page, err, _ = drive(tmp_path, cover_input=False, publish_at=None)
    assert isinstance(err, up.Stop)


# ---- waiting for the upload ------------------------------------------------------------------

def test_waits_for_the_upload_and_prints_progress_at_most_once_a_minute(tmp_path):
    page, result, lines = drive(tmp_path, upload_polls=80)  # 80 polls x 15 s = 20 minutes
    assert result["status"] == "success"
    progress = [ln for ln in lines if "upload" in ln.lower() and "%" in ln]
    assert 15 <= len(progress) <= 21  # about one a minute, not one a poll


def test_upload_error_text_stops_with_the_page_text_saved(tmp_path):
    page, err, _ = drive(tmp_path, upload_error="Something went wrong. Upload failed, try again")
    assert isinstance(err, up.Stop)
    saved = list((tmp_path / "stops").glob("*.txt"))
    assert saved and "Upload failed" in saved[0].read_text()
    assert page.submitted is None


def test_upload_that_never_finishes_stops_after_ninety_minutes(tmp_path):
    clock = FakeClock(START)
    page, err, _ = drive(tmp_path, clock=clock, upload_polls=10_000, publish_at=START + timedelta(days=1))
    assert isinstance(err, up.Stop) and "90 minutes" in str(err)
    assert START + timedelta(minutes=90) <= clock.now() < START + timedelta(minutes=92)


def test_next_enabled_while_uploading_is_clicked_and_the_final_step_waits(tmp_path):
    page, result, _ = drive(tmp_path, auto_advance=False, unseen_next=True)
    assert result["status"] == "success"


# ---- draft and schedule modes -----------------------------------------------------------------

def test_without_publish_at_the_episode_is_saved_as_a_draft(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None)
    assert page.submitted == "saved as a draft"
    assert result["mode"] == "draft"
    assert not any(sel == up.SCHED_LABEL or sel == up.FINAL_SCHEDULE for sel, _ in page.clicks)


def test_with_publish_at_the_schedule_is_set_and_scheduled(tmp_path):
    page, result, _ = drive(tmp_path)
    assert page.submitted == "scheduled" and result["mode"] == "scheduled"
    assert page.schedule_mode is True
    assert not any(sel == up.SAVE_DRAFT for sel, _ in page.clicks)


def test_schedule_is_filled_in_the_browsers_own_zone_not_eastern(tmp_path):
    # The form says "All times are local": 10:00 Eastern must be typed as 07:00 in a Pacific browser.
    page, result, _ = drive(tmp_path, browser_tz="America/Los_Angeles")
    assert page.date.value == "2026-12-07" and page.time.value == "07:00"
    assert result["scheduled_eastern"] == "2026-12-07 10:00 EST"


def test_schedule_can_roll_the_date_over_when_zones_differ(tmp_path):
    page, _, _ = drive(tmp_path, browser_tz="Asia/Tokyo")
    assert page.date.value == "2026-12-08" and page.time.value == "00:00"


def test_combined_datetime_input_is_supported(tmp_path):
    page, _, _ = drive(tmp_path, date_inputs="datetime", browser_tz="America/New_York")
    assert page.dtl.value == "2026-12-07T10:00"


def test_unknown_schedule_control_stops_before_the_final_button(tmp_path):
    page, err, _ = drive(tmp_path, date_inputs="custom")
    assert isinstance(err, up.Stop) and "schedule" in str(err).lower()
    assert page.submitted is None


def test_the_final_scheduled_time_is_displayed_for_the_owner(tmp_path):
    _, _, lines = drive(tmp_path)
    shown = [ln for ln in lines if "SCHEDULED FOR" in ln]
    assert shown and "2026-12-07 10:00 EST" in shown[0] and "America/Los_Angeles" in shown[0]


# ---- what must never be clicked ------------------------------------------------------------------

def test_delete_is_never_clicked_in_any_mode(tmp_path):
    for publish_at in (None, "default"):
        page, _, _ = drive(tmp_path, publish_at=publish_at)
        assert clicked(page, "Delete") == []


def test_a_publish_button_is_never_clicked_even_when_it_is_the_only_final_button(tmp_path):
    # If Spotify relabels the schedule button "Publish now" the driver must stop, not publish.
    page, err, _ = drive(tmp_path, final_label="Publish now")
    assert isinstance(err, up.Stop)
    assert page.submitted is None and clicked(page, "Publish now") == []


def test_a_final_label_that_is_not_exactly_schedule_is_refused(tmp_path):
    # "Schedule now" passes the destructive-word filter, so only the exact-label check stops it.
    page, err, _ = drive(tmp_path, final_label="Schedule now")
    assert isinstance(err, up.Stop) and "refusing" in str(err) and page.submitted is None


def test_the_destructive_word_filter_alone_refuses_a_publish_label():
    class L:
        def count(self): return 1
        def inner_text(self, timeout=None): return "Publish"
        def get_attribute(self, n): return None
        def click(self): raise AssertionError("clicked")

    class P:
        def locator(self, sel): return L()
    d = up.Driver(P(), now=lambda: START, sleep=lambda s: None, log=print, stop_dir=Path("/nonexistent-x"))
    with pytest.raises(up.Stop):
        d.click("button", "final")


@pytest.mark.parametrize("drift", ["title", "desc"])
def test_a_field_rewritten_after_filling_is_caught_by_the_final_readback(tmp_path, drift):
    page, err, _ = drive(tmp_path, drift=drift)
    assert isinstance(err, up.Stop) and "before the final click" in str(err) and page.submitted is None


def test_no_publish_now_without_publish_at(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, draft_button=False)
    assert isinstance(result, up.Stop) and page.submitted is None


def test_draft_mode_leaves_the_now_radio_alone(tmp_path):
    page, _, _ = drive(tmp_path, publish_at=None)
    assert page.schedule_mode is False


def test_safe_click_refuses_destructive_text():
    class P:
        clicks = []

        def locator(self, sel):
            outer = self

            class L:
                def count(self): return 1
                def inner_text(self, timeout=None): return "Delete episode"
                def get_attribute(self, n): return None
                def click(self): outer.clicks.append(sel)
            return L()
    d = up.Driver(P(), now=lambda: START, sleep=lambda s: None, log=print, stop_dir=Path("/nonexistent-x"))
    with pytest.raises(up.Stop):
        d.click("button.x", "a button")
    assert P.clicks == []


# ---- unexpected screens --------------------------------------------------------------------------

def test_unexpected_screen_after_next_stops_and_saves_text_and_screenshot(tmp_path):
    page, err, _ = drive(tmp_path, schedule_on="nowhere", draft_button=False)
    assert isinstance(err, up.Stop)
    assert list((tmp_path / "stops").glob("*.txt")) and list((tmp_path / "stops").glob("*.png"))
    assert page.submitted is None


def test_stop_message_names_the_saved_file(tmp_path):
    _, err, _ = drive(tmp_path, upload_error="Upload failed")
    assert str(tmp_path / "stops") in str(err)


# ---- after the click -----------------------------------------------------------------------------

def test_result_carries_the_episode_url_the_release_engine_greps(tmp_path):
    _, result, _ = drive(tmp_path)
    assert result["episode_url"] == f"https://open.spotify.com/episode/{EP_ID}"
    assert steps.SPOTIFY_URL.search(json.dumps(result)).group(1) == result["episode_url"]


def test_url_missing_is_reported_as_null_not_invented(tmp_path):
    # F-1: the list proves the episode exists (title row, Scheduled), but no link was readable: null, not invented
    _, result, _ = drive(tmp_path, post_click="episodes", list_href=False)
    assert result["status"] == "success" and result["episode_url"] is None


UNPROVEN = "final click done, result UNPROVEN: check Spotify before retrying"


@pytest.mark.parametrize("kw", [
    {"post_click": "nothing"},                      # still in the wizard
    {"post_click": "redirect"},                     # F-1: auth/error redirect, navigation away is not success
    {"post_click": "episodes", "row_status": "Published"},   # title present but not in the expected state
    {"post_click": "episodes", "dup_rows": True},   # two rows with the title: cannot tell which is ours
    {"post_click": "episodes", "raise_after_click": True},                    # F-1/F-14: any exception after the click is UNPROVEN too
])
def test_f1_a_click_without_positive_evidence_is_unproven_and_never_success(tmp_path, kw):
    page, err, _ = drive(tmp_path, **kw)
    assert isinstance(err, up.Stop) and UNPROVEN in str(err)
    assert page.final_clicked  # the click did happen: the message must warn against a blind retry
    saved = list((tmp_path / "stops").glob("*.txt"))
    assert saved


def test_f1_a_draft_is_proven_by_a_draft_row(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, post_click="episodes")
    assert result["mode"] == "draft" and result["episode_url"].endswith(EP_ID)


def test_f1_main_exits_nonzero_without_printing_an_episode_url_when_unproven(tmp_path, monkeypatch, capsys):
    rc, out, err = run_main(tmp_path, monkeypatch, FakeSpotify(post_click="redirect"))
    assert rc == 1 and "episode_url" not in out and "UNPROVEN" in err


# ---- metadata, files and the command -------------------------------------------------------------

def test_title_comes_from_the_hugo_page_when_it_exists_else_the_metadata(tmp_path):
    (tmp_path / "hugosite/content/episode").mkdir(parents=True)
    (tmp_path / "hugosite/content/episode/episode45.md").write_text('+++\ntitle = "Hugo Title 45"\n+++\n')
    meta = {"episode": {"hugo_title": "Meta Title"}}
    assert up.episode_title(45, meta, repo=tmp_path) == "Hugo Title 45"
    assert up.episode_title(46, meta, repo=tmp_path) == "Meta Title"


def test_main_upload_exit_codes_and_one_json_line(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    (repo / "episodes/Episode46").mkdir(parents=True)
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(
        {"episode": {"number": 46, "season": 1, "hugo_title": TITLE, "long_description": "Hook?\n\nBio."}}))
    monkeypatch.setattr(up, "REPO", repo)
    clock = FakeClock(START)
    page = FakeSpotify()
    monkeypatch.setattr(up, "default_set_description", page.set_description)
    video, cover = tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")
    import contextlib

    @contextlib.contextmanager
    def open_page(headless=True):
        yield page
    thumb = tmp_path / "t.png"
    thumb.write_bytes(b"t")
    argv = ["upload", "46", f"--video={video}", f"--cover={cover}", f"--thumbnail={thumb}",
            "--publish-at=2026-12-07T10:00",
            f"--stop-dir={tmp_path / 'stops'}"]
    rc = up.main(argv, open_page=open_page, now=clock.now, sleep=clock.sleep)
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0 and json.loads(out[-1])["episode_url"].endswith(EP_ID)
    # not logged in -> exit 2 with the login hint, not a traceback
    page2 = FakeSpotify(logged_in=False)

    @contextlib.contextmanager
    def open_page2(headless=True):
        yield page2
    rc2 = up.main(argv, open_page=open_page2, now=clock.now, sleep=clock.sleep)
    assert rc2 == up.EXIT_NOT_LOGGED_IN == 75 and "login" in capsys.readouterr().err


def test_main_refuses_missing_files_before_launching_a_browser(tmp_path):
    def boom(headless=True):
        raise AssertionError("browser must not start")
    rc = up.main(["upload", "46", f"--video={tmp_path / 'nope.mp4'}", f"--cover={tmp_path / 'nope.png'}"],
                 open_page=boom)
    assert rc == 2


def test_publish_episode_spotify_runs_the_cloak_uploader_and_keeps_the_cli(monkeypatch, tmp_path):
    seen = {}

    class R:
        returncode = 0

    def fake_run(argv, env=None, **kw):
        seen["argv"] = argv
        return R()
    monkeypatch.setattr(cmd.subprocess, "run", fake_run)
    app = typer.Typer()
    app.command()(cmd.run)
    r = CliRunner().invoke(app, ["46", "--video", "/v.mp4", "--cover", "/c.png", "--publish-at", "2026-12-07T10:00"])
    assert r.exit_code == 0
    argv = seen["argv"]
    assert "spotify_cloak_upload" in " ".join(argv) and "spotify_browser" not in " ".join(argv)
    assert argv[argv.index("upload") + 1] == "46"
    assert "--video=/v.mp4" in argv and "--cover=/c.png" in argv and "--publish-at=2026-12-07T10:00" in argv


def test_publish_episode_spotify_login_flag_opens_the_headed_login(monkeypatch):
    seen = {}

    class R:
        returncode = 0
    monkeypatch.setattr(cmd.subprocess, "run", lambda argv, env=None, **kw: seen.setdefault("argv", argv) and R())
    app = typer.Typer()
    app.command()(cmd.run)
    CliRunner().invoke(app, ["46", "--login"])
    assert seen["argv"][-1] == "login" and "upload" not in seen["argv"]


def test_the_release_step_invocation_still_matches_the_cli():
    # steps.spotify_publish builds: publish-episode-spotify <ep> --video= --cover= --publish-at=
    import inspect
    src = inspect.getsource(steps.spotify_publish)
    assert '"publish-episode-spotify"' in src and "--publish-at=" in src


# ---- review round 1 -----------------------------------------------------------------------------

def make_repo(tmp_path, monkeypatch, meta=None):
    repo = tmp_path / "repo"
    (repo / "episodes/Episode46").mkdir(parents=True)
    meta = meta if meta is not None else {"episode": {"number": 46, "season": 1, "hugo_title": TITLE,
                                                      "long_description": "Hook?\n\nBio."}}
    (repo / "episodes/Episode46/SIB_E46_metadata.yaml").write_text(yaml.safe_dump(meta))
    monkeypatch.setattr(up, "REPO", repo)
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "profile.lock")
    return repo


def run_main(tmp_path, monkeypatch, page, *, meta=None, publish_at="2026-12-07T10:00", clock=None, opened=None,
             extra=()):
    import contextlib
    make_repo(tmp_path, monkeypatch, meta)
    clock = clock or FakeClock(START)
    monkeypatch.setattr(up, "default_set_description", page.set_description)
    video, cover = tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")

    @contextlib.contextmanager
    def open_page(headless=True):
        if opened is not None:
            opened.append(1)
        yield page
    thumb = tmp_path / "t.png"
    thumb.write_bytes(b"t")
    argv = ["upload", "46", f"--video={video}", f"--cover={cover}", f"--thumbnail={thumb}",
            f"--stop-dir={tmp_path / 'stops'}"]
    if publish_at:
        argv.append(f"--publish-at={publish_at}")
    argv += list(extra)
    import io as _io
    from contextlib import redirect_stderr, redirect_stdout
    out, err = _io.StringIO(), _io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = up.main(argv, open_page=open_page, now=clock.now, sleep=clock.sleep)
    return rc, out.getvalue(), err.getvalue()


# F-2 / F-8: unambiguous schedule conversion ---------------------------------------------------

def test_f2_a_nonexistent_dst_gap_time_is_refused():
    with pytest.raises(ValueError, match="does not exist.*pick another time"):
        up.parse_publish_at("2026-03-08T02:30")


def test_f2_an_ambiguous_dst_fold_time_is_refused():
    with pytest.raises(ValueError, match="ambiguous.*pick another time"):
        up.parse_publish_at("2026-11-01T01:30")


def test_f2_the_same_wall_time_with_an_offset_is_exact_and_accepted():
    assert up.parse_publish_at("2026-11-01T01:30:00-05:00") == datetime(2026, 11, 1, 6, 30, tzinfo=ZoneInfo("UTC"))
    assert up.parse_publish_at("2026-11-01T01:30:00-04:00") == datetime(2026, 11, 1, 5, 30, tzinfo=ZoneInfo("UTC"))
    assert up.parse_publish_at("2026-12-07T15:00:00Z") == datetime(2026, 12, 7, 15, 0, tzinfo=ZoneInfo("UTC"))


def test_f2_a_time_that_is_ambiguous_in_the_forms_zone_is_refused_before_any_click(tmp_path):
    # 05:30Z on 2026-11-01 is 01:30 in a New York browser, which happens twice: typing it could mean either
    clock = FakeClock(datetime(2026, 10, 30, tzinfo=ET))
    when = datetime(2026, 11, 1, 5, 30, tzinfo=ZoneInfo("UTC"))
    page, err, _ = drive(tmp_path, publish_at=when, clock=clock, browser_tz="America/New_York")
    assert isinstance(err, up.Stop) and "ambiguous" in str(err) and "pick another time" in str(err)
    assert page.clicks == [] and page.uploads == []


def test_f2_a_gap_or_fold_main_exits_2_with_the_message(tmp_path, monkeypatch):
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), publish_at="2026-03-08T02:30",
                          clock=FakeClock(datetime(2026, 3, 1, tzinfo=ET)))
    assert rc == 2 and "does not exist" in err


# F-19: one parser with the engine -----------------------------------------------------------------

@pytest.mark.parametrize("value", ["1796640000", "1796640000000", "2026-12-07T10:00", "2026-12-07T10:00:00+00:00",
                                   "2026-12-07T15:00:00Z", "1796640000.5"])
def test_f19_the_driver_reads_every_value_exactly_as_the_engine_does(value):
    from scripts.podcast_lib.release.timeutil import parse_publish_time
    assert up.parse_publish_at(value) == parse_publish_time(value)


# F-3 / F-13: private stop dir, scrubbed text -------------------------------------------------------

def test_f3_default_stop_dir_is_under_the_users_private_config_not_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    d = up.default_stop_dir()
    assert d == tmp_path / ".config" / "sib-spotify" / "stops"
    assert not str(d).startswith("/tmp")


def test_f3_stop_dir_is_0700_and_files_are_0600(tmp_path):
    page, err, _ = drive(tmp_path, upload_error="Upload failed")
    d = tmp_path / "stops"
    assert d.stat().st_mode & 0o777 == 0o700
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in d.iterdir())


def test_f3_a_symlinked_stop_dir_is_not_written_through(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (tmp_path / "stops").symlink_to(target)
    page, err, _ = drive(tmp_path, upload_error="Upload failed")
    assert isinstance(err, up.Stop) and list(target.iterdir()) == []


def test_f3_account_email_and_credentials_are_scrubbed_from_saved_text(tmp_path):
    page, err, _ = drive(tmp_path, upload_error="Upload failed. Signed in as chad@example.com Authorization: Bearer abc123def456ghi789")
    text = next((tmp_path / "stops").glob("*.txt")).read_text()
    assert "chad@example.com" not in text and "abc123def456ghi789" not in text and "Upload failed" in text


# F-5 / F-10: description length -----------------------------------------------------------------------

def test_f5_an_over_long_visible_description_fails_before_any_browser_work(tmp_path):
    long_html = "<p>" + "a" * 4001 + "</p>"
    page = FakeSpotify()
    video, cover = tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")
    with pytest.raises(up.Stop, match="4001.*4000"):
        up.upload_episode(page, title=TITLE, description_html=long_html, number=46, season=1, video=video,
                          cover=cover, thumbnail=cover, publish_at=None, now=FakeClock(START).now, sleep=lambda s: None,
                          log=print, stop_dir=tmp_path / "stops", set_description=page.set_description)
    assert page.gotos == []


def test_f5_markup_and_entities_count_toward_the_limit(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None)  # sanity: normal description passes
    assert result["status"] == "success"
    assert up.description_problem("<p>" + "&amp;" * 4000 + "</p>")


# F-6: profile lock ---------------------------------------------------------------------------------

def test_f6_a_second_holder_of_the_profile_lock_fails_loudly(tmp_path):
    from scripts.podcast_lib import spotify_profile_lock as pl
    lock = tmp_path / "p.lock"
    with pl.profile_lock(lock):
        with pytest.raises(pl.ProfileBusy, match="another Spotify browser"):
            with pl.profile_lock(lock):
                pass
    with pl.profile_lock(lock):  # released on exit
        pass


def test_f6_main_does_not_launch_a_browser_while_the_profile_is_busy(tmp_path, monkeypatch):
    from scripts.podcast_lib import spotify_profile_lock as pl
    opened = []
    monkeypatch.setattr(up, "LOCK_PATH", tmp_path / "profile.lock")
    with pl.profile_lock(tmp_path / "profile.lock"):
        rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), opened=opened)
    assert rc == 1 and "another Spotify browser" in err and opened == []


def test_f6_the_edit_flow_takes_the_same_lock_before_it_launches_a_browser():
    src = (up.REPO / "scripts/podcast_lib/spotify_cloak.py").read_text()
    main_block = src[src.index('if __name__ == "__main__":'):]
    assert "profile_lock" in main_block
    assert main_block.index("profile_lock") < main_block.index("launch_persistent_context")


# F-4: no silent skip of the readback ----------------------------------------------------------------

def test_f4_a_review_screen_without_readback_inputs_stops_instead_of_skipping(tmp_path):
    # schedule on the Review screen is read back there, but title/description inputs are gone after Next
    page, err, _ = drive(tmp_path, schedule_on="review")
    assert isinstance(err, up.Stop) and "readback" in str(err) and page.submitted is None


def test_f4_a_single_screen_flow_is_fully_read_back_and_proceeds(tmp_path):
    page, result, _ = drive(tmp_path, schedule_on="details")
    assert result["mode"] == "scheduled"


def test_f4_draft_after_next_also_requires_the_readback(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, draft_on="review")
    assert isinstance(err, up.Stop) and "readback" in str(err) and page.submitted is None


def test_f4_a_review_screen_that_shows_title_and_description_text_counts_as_readback_for_a_draft(tmp_path):
    # Live finding: the wizard's Review step is a summary, not inputs. The Details readback covered the fields and
    # nothing is edited on the way, so the summary text must show the title and the description start.
    page, result, _ = drive(tmp_path, publish_at=None, draft_on="review", review_summary=True)
    assert result["mode"] == "draft"


def test_f4_a_summary_that_lacks_the_title_still_stops(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, draft_on="review", review_summary=False)
    assert isinstance(err, up.Stop) and page.submitted is None


def test_the_draft_is_saved_only_after_the_upload_progress_text_is_gone(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, upload_continues=6)
    assert result["mode"] == "draft" and page.polls_at_final == 0


# F-15: narrow upload error detection --------------------------------------------------------------

def test_f15_benign_words_mid_upload_do_not_stop_the_run(tmp_path):
    page, result, _ = drive(tmp_path, body_extra="Learn about error codes. If you see a problem, try again later "
                                                 "from our help center.")
    assert result["status"] == "success"


def test_f15_a_structural_alert_with_an_error_stops(tmp_path):
    page, err, _ = drive(tmp_path, alert_text="Error: this file type is not supported", upload_polls=5,
                         unseen_next=False)
    assert isinstance(err, up.Stop) and "upload or processing error" in str(err)


# F-16: documented title difference -----------------------------------------------------------------

def test_f16_title_without_a_hugo_page_is_hugo_title_not_a_generic_name(tmp_path):
    # Deliberate difference from spotify_cloak.episode_title: a new episode has no Hugo page yet (the page is
    # built after the Anchor RSS), and "Episode N" would publish an unusable title.
    assert up.episode_title(46, {"episode": {"hugo_title": TITLE}}, repo=tmp_path) == TITLE


# F-12: the gate runs before the browser ------------------------------------------------------------

def test_f12_a_too_soon_publish_at_never_launches_the_browser(tmp_path, monkeypatch):
    opened = []
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), publish_at="2026-12-07T00:05", opened=opened)
    assert rc == 1 and "10 minutes" in err and opened == []


# F-20: no tracebacks ---------------------------------------------------------------------------------

def test_f20_missing_metadata_key_exits_2_before_the_browser_opens(tmp_path, monkeypatch):
    opened = []
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), meta={"episode": {"number": 46}}, opened=opened)
    assert rc == 2 and "hugo_title" in err and "Traceback" not in err and opened == []


def test_f20_a_playwright_error_mid_run_writes_a_stop_dump_and_exits_1(tmp_path, monkeypatch):
    class Boom(FakeSpotify):
        def inner_text(self, sel):
            if self.screen == "uploading":
                raise RuntimeError("Timeout 30000ms exceeded. token=abc123def456ghi789jkl")
            return super().inner_text(sel)
    rc, _, err = run_main(tmp_path, monkeypatch, Boom())
    assert rc == 1 and "Traceback" not in err and "abc123def456ghi789jkl" not in err
    assert list((tmp_path / "stops").glob("*exception*.txt"))


def test_live_hidden_duplicate_new_episode_link_is_ignored(tmp_path):
    # Live run 2026-12-07: the Episodes page matched a[href$="/episode/wizard"] twice, one of them hidden.
    page, result, _ = drive(tmp_path, publish_at=None)
    assert result["status"] == "success"
    assert up.NEW_EPISODE.endswith(":visible")


def test_live_a_transient_second_new_episode_link_while_the_page_renders_is_waited_out(tmp_path):
    # Live run 2026-12-07 05:06: the visible match count was 2 right after load and 1 once the page settled.
    page, result, _ = drive(tmp_path, publish_at=None, transient_links=4)
    assert result["status"] == "success" and page.uploads


def test_live_the_sidebar_create_link_is_not_a_second_new_episode_link(tmp_path):
    # Live run 2026-12-07: a[href$="/episode/wizard"]:visible matched the violet button AND the sidebar "Create".
    assert up.NEW_EPISODE.startswith("main ")
    page, result, _ = drive(tmp_path, publish_at=None)
    assert result["status"] == "success" and page.clicks[0][0] == up.NEW_EPISODE


# ---- resume an existing empty draft (never a second episode) -------------------------------------

def test_resume_opens_the_draft_wizard_verifies_it_and_never_clicks_new_episode(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True)
    assert result["mode"] == "draft"
    assert f"{up.SHOW_PREFIX}/episode/{DRAFT_ID}/wizard" in page.gotos
    assert not any(sel == up.NEW_EPISODE for sel, _ in page.clicks)
    assert page.uploads[0][0] == up.FILE_INPUT


def test_resume_refuses_a_draft_that_is_not_untitled(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True,
                         resume_row_text="Episode 46 | something else")
    assert isinstance(err, up.Stop) and "Untitled" in str(err) and page.uploads == []


def test_resume_refuses_an_id_that_is_not_in_the_list(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=False)
    assert isinstance(err, up.Stop) and page.uploads == []


def test_resume_refuses_a_wizard_that_already_has_a_title_or_media(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True, resume_has_title=True)
    assert isinstance(err, up.Stop) and "not empty" in str(err) and page.uploads == []


def test_a_fresh_run_refuses_while_an_untitled_draft_exists_and_names_the_resume_option(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, untitled_draft=True)
    assert isinstance(err, up.Stop) and "--resume-draft" in str(err)
    assert not any(sel == up.NEW_EPISODE for sel, _ in page.clicks) and page.uploads == []


def test_a_fresh_run_refuses_when_an_episode_with_this_title_already_exists(tmp_path):
    page = FakeSpotify(body_extra="")
    page.existing_title_row = True
    page, err, _ = drive(tmp_path, page, publish_at=None)
    assert isinstance(err, up.Stop) and "already" in str(err) and page.uploads == []


def test_main_rejects_a_malformed_resume_id_before_anything_else(tmp_path, monkeypatch):
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), publish_at=None, extra=["--resume-draft=../x"])
    assert rc == 2 and "resume-draft" in err


def test_the_command_passes_the_new_flags_through(monkeypatch):
    seen = {}

    class R:
        returncode = 0
    monkeypatch.setattr(cmd.subprocess, "run", lambda argv, env=None, **kw: seen.setdefault("argv", argv) and R())
    app = typer.Typer()
    app.command()(cmd.run)
    CliRunner().invoke(app, ["46", "--video", "/v.mp4", "--resume-draft", DRAFT_ID, "--allow-no-cover"])
    assert f"--resume-draft={DRAFT_ID}" in seen["argv"] and "--allow-no-cover" in seen["argv"]


def test_generating_preview_is_not_done_either(tmp_path):
    # Live 2026-12-07: after the upload bar the wizard shows "Generating preview" at the bottom.
    page, result, _ = drive(tmp_path, publish_at=None, upload_continues=4, continues_text="Generating preview")
    assert result["mode"] == "draft" and page.polls_at_final == 0


def test_resume_with_media_already_attached_skips_the_upload_and_fills_the_details(tmp_path):
    # Live 2026-12-07: the aborted run's media was kept; the draft wizard opens at Details, empty title, "Preview ready!".
    page, result, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True,
                            resume_state="attached")
    assert result["mode"] == "draft" and page.title.value == TITLE
    assert not any(sel == up.FILE_INPUT for sel, _ in page.uploads)
    assert not any(sel == up.NEW_EPISODE for sel, _ in page.clicks)


def test_resume_with_media_attached_but_a_title_already_typed_is_refused(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True,
                         resume_state="attached", attached_title="Something else")
    assert isinstance(err, up.Stop) and "not empty" in str(err) and page.submitted is None


@pytest.mark.parametrize("sel,label", [(up.NEXT, "Next"), (up.FINAL_SCHEDULE, "Schedule"), (up.CROP_FINISH, "Save"),
                                       (up.COVER_CHANGE, "Change")])
def test_live_button_selectors_also_match_a_label_wrapped_in_a_span(sel, label):
    # Live 2026-12-07: the encore primary buttons are <button><span>Save</span></button>; Playwright's :text-is on the
    # button alone does not match them (the span is the smallest match), which left the crop dialog unconfirmed.
    assert f'button:has(> span:text-is("{label}"))' in sel and f'button:text-is("{label}")' in sel


def test_live_draft_button_selector_covers_both_labels_in_both_shapes():
    for label in ("Save as draft", "Save draft"):
        assert f'button:has(> span:text-is("{label}"))' in up.SAVE_DRAFT and f'button:text-is("{label}")' in up.SAVE_DRAFT


# ---- live: the Review step has no Save as draft; Next already saved the draft --------------------------------

def test_live_draft_is_saved_by_next_and_proven_by_the_list_without_touching_publish(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, draft_autosave=True, draft_button=False,
                            post_click="episodes")
    assert result["mode"] == "draft" and result["episode_url"].endswith(EP_ID)
    assert clicked(page, "Next") and clicked(page, "Publish") == [] and clicked(page, "Back") == []


def test_live_a_draft_saved_by_next_still_needs_the_list_proof(tmp_path):
    page, err, _ = drive(tmp_path, publish_at=None, draft_autosave=True, draft_button=False,
                         post_click="nothing")
    assert isinstance(err, up.Stop) and UNPROVEN in str(err)


def test_live_publish_is_never_clicked_even_when_it_is_the_only_button_on_review(tmp_path):
    page, err, _ = drive(tmp_path, publish_at="default", draft_autosave=True, draft_button=False)
    assert clicked(page, "Publish") == []


def test_live_an_episode_id_in_a_wizard_url_is_not_proof(tmp_path):
    # The wizard URL carries the draft id from the moment the upload starts; only /details or the list proves a save.
    page = FakeSpotify(draft_autosave=True, draft_button=False, post_click="nothing")
    orig = page._next

    def next_with_id_url():
        orig()()
        page.url = f"{up.SHOW_PREFIX}/episode/{EP_ID}/wizard"
    page._next = lambda: next_with_id_url
    page, err, _ = drive(tmp_path, page, publish_at=None)
    assert isinstance(err, up.Stop) and UNPROVEN in str(err)


# ---- the custom 16:9 video thumbnail (Details step) ----------------------------------------------

T_INPUT = "#thumbnail-list input#uploadAreaInput"
T_DELETE = "#thumbnail-list button[aria-label=Delete]"


def test_thumbnail_goes_into_the_thumbnail_list_input_not_the_video_input(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None)
    assert (T_INPUT, str(tmp_path / "t.png")) in page.uploads
    assert [p for s, p in page.uploads if s == up.FILE_INPUT] == [str(tmp_path / "v.mp4")]
    assert result["thumbnail"] == "set" and page.thumb_selected
    assert not any(s == T_DELETE for s, _ in page.clicks)


def test_resumed_details_page_with_two_upload_inputs_uses_the_scoped_one(tmp_path):
    page, _, _ = drive(tmp_path, publish_at=None, resume_id=DRAFT_ID, untitled_draft=True, resume_state="attached")
    assert [s for s, p in page.uploads if p.endswith("t.png")] == [T_INPUT]


def test_a_stored_thumbnail_is_deleted_through_the_dialog_and_then_replaced(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, thumb_stored=True, draft_autosave=True, draft_button=False,
                            post_click="episodes")
    order = [s for s, _ in page.clicks if s in (T_DELETE, up.THUMB_CONFIRM, up.NEXT)]
    assert order == [T_DELETE, up.THUMB_CONFIRM, up.NEXT]
    assert page.thumb_stored == str(tmp_path / "t.png") and result["thumbnail"] == "set"
    assert not any(s == 'button[aria-label="Delete"]' for s, _ in page.clicks)  # no other Delete, ever


@pytest.mark.parametrize("kw,words", [
    (dict(thumb_list=False), "thumbnail list"),
    (dict(thumb_takes=False), "not shown as selected"),
    (dict(thumb_stored=True, thumb_dialog=False), "dialog"),
    (dict(thumb_stored=True, thumb_extra_delete=True), "exactly one"),
])
@pytest.mark.parametrize("publish_at", [None, "default"])
def test_a_thumbnail_that_cannot_be_set_stops_before_next(tmp_path, kw, words, publish_at):
    page, err, _ = drive(tmp_path, publish_at=publish_at, **kw)
    assert isinstance(err, up.Stop) and "thumbnail" in str(err) and words in str(err)
    assert "--allow-no-thumbnail" in str(err)
    assert page.submitted is None and not any(s in (up.NEXT, up.FINAL_SCHEDULE) for s, _ in page.clicks)


def test_allow_no_thumbnail_continues_with_a_loud_warning(tmp_path):
    page, result, lines = drive(tmp_path, publish_at=None, thumb_list=False, allow_no_thumbnail=True)
    assert result["status"] == "success" and result["thumbnail"] == "NOT SET"
    assert any("THUMBNAIL NOT SET: set it by hand" in ln for ln in lines)


def test_thumbnail_is_set_only_after_the_upload_and_preview_are_done(tmp_path):
    # Auto frames can fill the first slot while the video is still processing.
    page, result, _ = drive(tmp_path, publish_at=None, upload_continues=5)
    assert page.polls_at_thumb == 0 and result["thumbnail"] == "set"


def test_a_thumbnail_that_lost_its_selection_stops_before_the_final_click(tmp_path):
    page, err, _ = drive(tmp_path, thumb_lost_on_schedule=True)
    assert isinstance(err, up.Stop) and "thumbnail" in str(err) and page.submitted is None


def test_draft_mode_clicks_nothing_on_review(tmp_path):
    page, result, _ = drive(tmp_path, publish_at=None, draft_autosave=True, draft_button=False, post_click="episodes")
    assert result["mode"] == "draft" and page.clicks[-1][0] == up.NEXT


def test_main_refuses_a_missing_thumbnail_before_the_browser(tmp_path, monkeypatch):
    opened = []
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), opened=opened,
                          extra=[f"--thumbnail={tmp_path / 'nope.png'}"])
    assert rc == 2 and "thumbnail" in err and opened == []


def test_the_default_thumbnail_is_the_blue_16x9_render():
    assert up._thumbnail_default(46).parts[-2:] == ("d2", "thumbnail-youtube-1920x1080-blue.png")


def test_the_command_passes_the_thumbnail_flags_through(monkeypatch):
    seen = {}

    class R:
        returncode = 0
    monkeypatch.setattr(cmd.subprocess, "run", lambda argv, env=None, **kw: seen.setdefault("argv", argv) and R())
    app = typer.Typer()
    app.command()(cmd.run)
    CliRunner().invoke(app, ["46", "--thumbnail", "/t.png", "--allow-no-thumbnail"])
    assert "--thumbnail=/t.png" in seen["argv"] and "--allow-no-thumbnail" in seen["argv"]


# ---- the description is the YouTube description ---------------------------------------------------

def test_a_description_over_4000_characters_never_opens_the_browser(tmp_path, monkeypatch):
    opened = []
    meta = {"episode": {"number": 46, "hugo_title": TITLE, "long_description": "Hook?\n\n" + "a" * 4001}}
    rc, _, err = run_main(tmp_path, monkeypatch, FakeSpotify(), meta=meta, opened=opened)
    assert rc == 1 and "4000" in err and opened == []


def test_the_review_summary_readback_handles_line_breaks_and_links(tmp_path):
    class P:
        def inner_text(self, sel):
            return "Review and publish\nFirst line\nsee https://a.example now"
    d = up.Driver(P(), now=None, sleep=None, log=None, stop_dir=tmp_path)
    html = '<p>First line<br>see <a href="https://a.example">https://a.example</a> now</p>'
    assert d._summary_shows("description", html)


@pytest.mark.parametrize("lists", [0, 2])
def test_a_thumbnail_list_that_is_gone_or_doubled_stops_before_the_final_click(tmp_path, lists):
    # Why: "the list is not there" is not evidence that our image is still the selected one.
    page, err, _ = drive(tmp_path, thumb_lists_on_schedule=lists)
    assert isinstance(err, up.Stop) and "thumbnail" in str(err) and page.submitted is None


@pytest.mark.parametrize("lists", [0, 2])
def test_before_next_there_must_be_exactly_one_list_with_our_image_selected(tmp_path, lists):
    page2 = FakeSpotify(schedule_on="review")
    d = up.Driver(page2, now=FakeClock(START).now, sleep=lambda s: None, log=print, stop_dir=tmp_path / "s")
    page2.screen, page2.thumb_stored, page2.thumb_selected = "details", "x", True
    d.check_thumbnail_kept(SPEC_STRICT)  # one list, selected: fine
    page2.thumb_lists_on_schedule, page2.schedule_mode = lists, True
    with pytest.raises(up.Stop, match="thumbnail"):
        d.check_thumbnail_kept(SPEC_STRICT)


def test_allow_no_thumbnail_covers_a_selection_lost_later(tmp_path):
    page, result, lines = drive(tmp_path, thumb_lost_on_schedule=True, allow_no_thumbnail=True)
    assert result["thumbnail"] == "NOT SET" and any("THUMBNAIL NOT SET" in ln for ln in lines)


class SPEC_STRICT:
    allow_no_thumbnail = False
