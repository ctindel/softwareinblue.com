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
from tests.spotify_upload_fakes import EP_ID, FakeClock, FakeSpotify

ET = ZoneInfo("America/New_York")
START = datetime(2026, 12, 7, 0, 0, tzinfo=ET)
HTML = "<p>Hook?</p><p>Bio.</p>"
TITLE = "Episode 46 | Jenny White | Strategic Account Director at Televerde"


def drive(tmp_path, page=None, *, publish_at="default", clock=None, season=1, **page_kw):
    clock = clock or FakeClock(START)
    page = page or FakeSpotify(**page_kw)
    if publish_at == "default":
        publish_at = datetime(2026, 12, 7, 10, 0, tzinfo=ET)
    lines: list[str] = []
    video, cover = tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")
    kw = dict(title=TITLE, description_html=HTML, number=46, season=season, video=video, cover=cover,
              publish_at=publish_at, now=clock.now, sleep=clock.sleep, log=lines.append,
              stop_dir=tmp_path / "stops", set_description=page.set_description)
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

def test_new_episode_link_must_be_unique(tmp_path):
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


def test_cover_is_uploaded_and_the_crop_dialog_confirmed(tmp_path):
    page, _, _ = drive(tmp_path)
    assert (up.COVER_INPUT, str(tmp_path / "c.png")) in page.uploads
    assert page.crop_open is False and clicked(page, "Finish")


def test_missing_cover_input_stops_loudly(tmp_path):
    page, err, _ = drive(tmp_path, cover_input=False)
    assert isinstance(err, up.Stop) and "cover" in str(err)
    assert page.submitted is None


def test_crop_dialog_that_never_appears_stops(tmp_path):
    page, err, _ = drive(tmp_path, crop_dialog=False)
    assert isinstance(err, up.Stop) and "cover" in str(err)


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


def test_schedule_on_a_separate_review_screen(tmp_path):
    page, result, _ = drive(tmp_path, schedule_on="review")
    assert result["mode"] == "scheduled" and page.time.value == "07:00"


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


def test_unconfirmed_submit_stops_and_says_not_to_rerun_blindly(tmp_path):
    page, err, _ = drive(tmp_path, post_click="nothing")
    assert isinstance(err, up.Stop) and "clicked" in str(err) and "do not re-run" in str(err).lower()


def test_url_missing_is_reported_as_null_not_invented(tmp_path):
    _, result, _ = drive(tmp_path, post_click="episodes")
    assert result["status"] == "success" and result["episode_url"] is None


# ---- metadata, files and the command -------------------------------------------------------------

def test_title_comes_from_the_hugo_page_when_it_exists_else_the_metadata(tmp_path):
    (tmp_path / "hugosite/content/episode").mkdir(parents=True)
    (tmp_path / "hugosite/content/episode/episode45.md").write_text('+++\ntitle = "Hugo Title 45"\n+++\n')
    meta = {"episode": {"hugo_title": "Meta Title"}}
    assert up.episode_title(45, meta, repo=tmp_path) == "Hugo Title 45"
    assert up.episode_title(46, meta, repo=tmp_path) == "Meta Title"


def test_description_is_the_spotify_browser_rendering():
    from scripts.podcast_lib import spotify_browser
    meta = {"episode": {"long_description": "Hook?\n\nBio.", "links_mentioned": ["A: https://a.example"]}}
    assert up.build_description(meta) == spotify_browser._episode_description_html(meta)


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
    argv = ["upload", "46", f"--video={video}", f"--cover={cover}", "--publish-at=2026-12-07T10:00",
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
    assert rc2 == 2 and "login" in capsys.readouterr().err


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
