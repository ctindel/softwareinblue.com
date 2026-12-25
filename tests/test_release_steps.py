from __future__ import annotations

import copy
import fcntl
import json
import os
from datetime import timedelta

import pytest

from scripts.podcast_lib import asset_sync, config
from scripts.podcast_lib.release import feed, steps
from scripts.podcast_lib.release.advance import advance
from scripts.podcast_lib.release.context import Context, RunResult
from scripts.podcast_lib.release.grants import GrantStore
from scripts.podcast_lib.release.state import ReleaseState
from tests.release_fakes import T0, FakeIO, anchor_items, isolate_asset_sync, new_state, podtrac, rss, write_meta

STEPS = steps.build_steps()
BASE = 47


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    write_meta(io)
    return io


def test_step_table_dependencies_enforce_feed_before_site_deploy():
    """The site build fetches the Anchor RSS, so deploying earlier ships a stale Podtrac feed."""
    by = {s.name: s for s in STEPS}
    names = [s.name for s in STEPS]
    assert "wait_anchor_feed" in by["site_deploy"].deps
    assert by["wait_amplify_build"].deps == ("site_deploy",)
    assert by["verify_podtrac_feed"].deps == ("wait_amplify_build",)
    for s in STEPS:  # every dependency is defined earlier in the table
        assert all(names.index(d) < names.index(s.name) for d in s.deps)
    assert {s.name for s in STEPS if s.external} == {"youtube_publish", "spotify_publish", "site_deploy"}


# ---- site images (publish_site_assets) ----------------------------------------------------------

SITE_IMG = "hugosite/static/img/episode/Episode46/w1"


def test_publish_site_assets_is_a_local_step_after_thumbnails_and_before_the_deploy():
    """Why: the two images must be in the tracked tree before the deploy commits it. The copy is local, so it
    needs no go; only the deploy that publishes the commit does."""
    by = {s.name: s for s in STEPS}
    names = [s.name for s in STEPS]
    assert by["publish_site_assets"].deps == ("thumbnails",) and not by["publish_site_assets"].external
    assert names.index("publish_site_assets") < names.index("episode_page")
    assert "publish_site_assets" in by["site_deploy"].deps


def test_the_site_images_count_as_done_only_when_both_copies_match_the_generated_ones(io):
    """Why: a stale copy must not count as done, or the deploy would ship yesterday's cover."""
    from scripts.podcast_lib.release import site_assets
    state = new_state(io, done=("thumbnails",))
    assert steps._assets_done(io.ctx, state) is None
    site_assets.publish(46, io.repo)
    assert steps._assets_done(io.ctx, state).status == "done"
    (io.repo / SITE_IMG / "podcast-cover-3000x3000.png").write_bytes(b"stale")
    assert steps._assets_done(io.ctx, state) is None


def test_a_missing_generated_image_fails_the_step_and_the_deploy_never_starts(io):
    """Why: the Episode46 profile picture is not rendered yet. The step must fail and name the file, and the deploy
    must not commit or push a page whose image is not in the tree."""
    state = new_state(io, done=("thumbnails", "episode_page", "wait_anchor_feed"), youtube_id="FULL46_abcd",
                      anchor_ready_at=T0.isoformat())
    (io.repo / "design/generated/Episode46/w1/profilepic-instagram-320x320.png").unlink()
    _git_script(io)
    r = advance(state, STEPS, io.ctx, only=["publish_site_assets"])
    assert r.steps[0]["status"] == "failed" and "profilepic-instagram-320x320.png" in r.steps[0]["message"]
    advance(state, STEPS, io.ctx, only=["site_deploy"], go=["site_deploy"])
    assert not any(c.startswith(("git add", "git commit", "git push")) for c in _cmds(io))


def test_the_deploy_adds_the_two_site_images_by_name_and_never_the_episode_folder(io):
    """Why: the episode folder also holds tracked design leftovers (c1, d2 ...); a whole-folder `git add` would
    commit them, and anything else that appears there later."""
    from scripts.podcast_lib.release import site_assets
    new_state(io, done=("thumbnails",))
    site_assets.publish(46, io.repo)
    stray = io.repo / "hugosite/static/img/episode/Episode46/c1/old.png"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"x")
    paths = steps._site_paths(io.ctx)
    assert sorted(p for p in paths if "img/episode" in p) == [
        f"{SITE_IMG}/podcast-cover-3000x3000.png", f"{SITE_IMG}/profilepic-instagram-320x320.png"]


# ---- Anchor wait -------------------------------------------------------------

def test_anchor_wait_polls_until_the_episode_appears_then_records_guid_and_time(io):
    state = new_state(io, done=("spotify_publish",))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    r = advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    assert r.exit_code == 3 and "not in" in r.steps[0]["message"] and r.wake_in == 300

    io.clock.tick(120)  # too early: must not even fetch
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE, newest=46)))
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 3

    io.clock.tick(180)
    r = advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    assert r.exit_code == 0
    assert state.facts["anchor_guid"] == "guid-46"
    assert state.facts["anchor_ready_at"] == (T0 + timedelta(seconds=300)).isoformat()


def test_anchor_wait_treats_http_errors_as_not_yet_never_as_failure(io):
    state = new_state(io, done=("spotify_publish",))
    io.urls[feed.ANCHOR_RSS_URL] = (503, "")
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 3


def test_anchor_wait_times_out_after_24h_naming_the_anchor_feed(io):
    state = new_state(io, done=("spotify_publish",))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    io.clock.tick(24 * 3600 + 1)
    r = advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    assert r.exit_code == 1 and r.steps[0]["message"].startswith("Anchor feed: timed out")


# ---- publish steps -------------------------------------------------------------

def test_spotify_publish_is_skipped_when_the_feed_already_has_the_episode(io):
    """Idempotency: a re-run after a crash must not upload the episode twice."""
    state = new_state(io, done=("thumbnails",))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE, newest=46)))
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert state.status("spotify_publish") == "done" and io.spawned == []


def test_spotify_publish_without_go_only_describes(io):
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-08T10:00")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert io.spawned == [] and r.exit_code == 5 and "go_spotify_publish" in r.needs_user
    assert "publish-episode-spotify 46" in r.steps[0]["message"] and "--publish-at=2026-12-08T10:00" in r.steps[0]["message"]
    assert "--video=" in r.steps[0]["message"] and "--cover=" in r.steps[0]["message"]


def test_spotify_publish_runs_detached_and_reports_failure_with_link_and_log(io):
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-08T10:00")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    assert advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"]).exit_code == 3
    assert len(io.spawned) == 1 and state.step("spotify_publish")["pid"]
    io.clock.tick(121)
    assert advance(state, STEPS, io.ctx, only=["spotify_publish"]).exit_code == 3  # still running
    io.finish("spotify_publish", 1)
    io.clock.tick(121)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.exit_code == 1 and len(io.spawned) == 1
    assert r.steps[0]["message"].startswith("Spotify publish: rc=1") and "spotify_publish.log" in r.steps[0]["message"]


def _spotify_started(io):
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-08T10:00")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    return state


def test_f17_a_logged_out_profile_blocks_on_the_owner_with_the_login_command(io):
    """The uploader exits 75 before touching Spotify when the saved profile is logged out: nothing was uploaded,
    so the engine asks the owner to log in (like youtube's 75) instead of reporting a plain failure."""
    from scripts.podcast_lib import spotify_cloak_upload as up
    state = _spotify_started(io)
    io.finish("spotify_publish", up.EXIT_NOT_LOGGED_IN)
    io.clock.tick(121)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.exit_code == 5 and r.needs_user == ["spotify_login_confirmed"]
    msg = r.steps[0]["message"]
    assert f"run: python3 podcast.py publish-episode-spotify {io.ctx.episode} --login" in msg
    assert state.step("spotify_publish")["status"] == "blocked_on_user"


def test_f17_after_the_owner_confirms_the_login_a_new_go_starts_a_new_attempt_without_a_2fa_env(io):
    from scripts.podcast_lib import spotify_cloak_upload as up
    from scripts.podcast_lib.release import intake
    state = _spotify_started(io)
    io.finish("spotify_publish", up.EXIT_NOT_LOGGED_IN)
    io.clock.tick(121)
    advance(state, STEPS, io.ctx, only=["spotify_publish"])
    intake.answer(io.ctx, state, "spotify_login_confirmed", "yes")
    (io.log_dir / "spotify_publish.rc").unlink()
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert len(io.spawned) == 2
    assert io.spawn_env[1] in (None, {}) and not state.facts.get("spotify_login_required")


def test_f17_the_login_question_exists_only_while_a_login_is_missing(io):
    from scripts.podcast_lib.release import intake
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-08T10:00")
    rows = {r["key"] for r in intake.checklist(io.ctx, state)}
    assert "spotify_login_confirmed" not in rows
    state.facts["spotify_login_required"] = True
    rows = {r["key"]: r for r in intake.checklist(io.ctx, state)}
    assert rows["spotify_login_confirmed"]["status"] == "missing"


def test_f17_exit_2_and_a_stale_2fa_word_are_plain_failures(io):
    """The old 2FA marker is gone: only the exit code decides, and exit 2 (bad arguments) is a failure."""
    state = _spotify_started(io)
    io.finish("spotify_publish", 2)
    (io.log_dir / "spotify_publish.log").write_text("Enter the Spotify verification code: EOFError")
    io.clock.tick(121)
    assert advance(state, STEPS, io.ctx, only=["spotify_publish"]).exit_code == 1


def test_f17_the_spotify_child_is_started_without_a_2fa_code_in_its_environment(io):
    _spotify_started(io)
    assert io.spawn_env[0] in (None, {})


def test_dead_process_without_result_is_a_loud_failure(io):
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-08T10:00")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    io.alive.clear()  # e.g. reboot
    io.clock.tick(121)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.exit_code == 1 and "exited without a result" in r.steps[0]["message"]


YT = ('<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
      "<entry><yt:videoId>FULL46_abcd</yt:videoId><title>Episode 46 | Jenny White | CRO at Televerde</title></entry></feed>")


def test_youtube_wait_finds_the_id_checks_it_is_public_and_records_the_link(io):
    state = new_state(io, done=("thumbnails", "youtube_publish"))
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, "<feed xmlns='http://www.w3.org/2005/Atom'/>")
    assert advance(state, STEPS, io.ctx, only=["youtube_wait_public"]).exit_code == 3
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, YT)
    io.urls["https://www.youtube.com/oembed"] = (401, "")
    io.clock.tick(301)
    assert advance(state, STEPS, io.ctx, only=["youtube_wait_public"]).exit_code == 3
    io.urls["https://www.youtube.com/oembed"] = (200, "{}")
    io.clock.tick(301)
    assert advance(state, STEPS, io.ctx, only=["youtube_wait_public"]).exit_code == 0
    assert state.facts["youtube_id"] == "FULL46_abcd"
    assert "youtube_full: https://youtu.be/FULL46_abcd" in (io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text()


def test_youtube_publish_skipped_when_title_is_already_on_the_channel(io):
    state = new_state(io, done=("thumbnails",))
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, YT)
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["all"])
    assert state.status("youtube_publish") == "done" and io.spawned == []


# ---- transcribe ------------------------------------------------------------------

def test_transcribe_does_not_start_a_second_run_while_another_is_active(io, tmp_path):
    (tmp_path / "artifacts").mkdir(mode=0o700)   # config.py requires an owner-only artifacts base
    run_dir = tmp_path / "artifacts" / "Episode46" / "20261205-14:00:00"
    run_dir.mkdir(parents=True)
    (run_dir / "audio.wav").write_bytes(b"x")
    os.utime(run_dir / "audio.wav", (T0.timestamp() - 60, T0.timestamp() - 60))
    state = new_state(io, episode_folder="/eps/Episode46")
    out = steps.transcribe(io.ctx, state, True)
    assert out.status == "waiting" and io.spawned == []
    (run_dir / "transcript.json").write_text("{}")
    assert steps._transcript_done(io.ctx, state).status == "done"


def test_transcribe_starts_when_no_run_exists(io):
    state = new_state(io, episode_folder="/eps/Episode46")
    out = steps.transcribe(io.ctx, state, True)
    assert out.status == "running" and io.spawned[0][-2:] == ["transcribe", "/eps/Episode46"]


# ---- pages / deploy -----------------------------------------------------------------

def test_episode_page_is_written_once_and_never_overwritten_with_another_id(io):
    state = new_state(io, youtube_id="FULL46_abcd")
    assert steps.episode_page(io.ctx, state, True).status == "done"
    page = io.repo / "hugosite/content/episode/episode46.md"
    assert 'youtube = "FULL46_abcd"' in page.read_text()
    assert steps.episode_page(io.ctx, state, True).status == "done"
    state.facts["youtube_id"] = "OTHER_abcde"
    out = steps.episode_page(io.ctx, state, True)
    assert out.status == "failed" and "different youtube id" in out.message


def _page_path(io):
    return io.repo / "hugosite/content/episode/episode46.md"


def _prepared_page(io, body_edit=None):
    """A page written before the video existed: the rendered page with an empty youtube id."""
    from scripts.podcast_lib.release import pages
    meta = steps.load_meta(io.ctx)
    text = pages.render_episode_page(meta, "AAAAAAAAAAA").replace('\nyoutube = "AAAAAAAAAAA"\n', '\nyoutube = ""\n')
    if body_edit:
        text = body_edit(text)
    _page_path(io).parent.mkdir(parents=True, exist_ok=True)
    _page_path(io).write_text(text)
    return text


def test_episode_page_prepared_without_video_gets_only_its_id_filled_in(io):
    text = _prepared_page(io)
    out = steps.episode_page(io.ctx, new_state(io, youtube_id="FULL46_abcd"), True)
    assert out.status == "done"
    assert _page_path(io).read_text() == text.replace('\nyoutube = ""\n', '\nyoutube = "FULL46_abcd"\n', 1)


def test_a_stale_page_body_is_refused_naming_the_file_and_the_first_differing_line(io):
    """F-16: the site step only fills in the id, so an older hand-written body would go live unnoticed."""
    text = _prepared_page(io, lambda t: t.replace("Second paragraph.", "An older body."))
    out = steps.episode_page(io.ctx, new_state(io, youtube_id="FULL46_abcd"), True)
    assert out.status == "failed"
    assert "hugosite/content/episode/episode46.md" in out.message and "line 3 of the body" in out.message
    assert "An older body." in out.message and "Second paragraph." in out.message and "--keep-page-body" in out.message
    assert _page_path(io).read_text() == text  # nothing was written


def test_a_stale_body_is_also_refused_when_the_page_already_has_the_id(io):
    text = _prepared_page(io, lambda t: t.replace("Second paragraph.", "An older body.")
                          .replace('\nyoutube = ""\n', '\nyoutube = "FULL46_abcd"\n'))
    out = steps.episode_page(io.ctx, new_state(io, youtube_id="FULL46_abcd"), True)
    assert out.status == "failed" and "An older body." in out.message
    assert _page_path(io).read_text() == text


def test_keep_page_body_keeps_the_existing_body_and_fills_the_id(io):
    text = _prepared_page(io, lambda t: t.replace("Second paragraph.", "An older body."))
    io.ctx.keep_page_body = True
    out = steps.episode_page(io.ctx, new_state(io, youtube_id="FULL46_abcd"), True)
    assert out.status == "done"
    assert _page_path(io).read_text() == text.replace('\nyoutube = ""\n', '\nyoutube = "FULL46_abcd"\n', 1)


def test_trailing_whitespace_and_blank_edges_do_not_count_as_a_stale_body(io):
    _prepared_page(io, lambda t: t.replace("Second paragraph.", "Second paragraph.  ") + "\n\n")
    assert steps.episode_page(io.ctx, new_state(io, youtube_id="FULL46_abcd"), True).status == "done"


def test_the_advance_flag_keep_page_body_reaches_the_step_context(io, monkeypatch):
    from typer.testing import CliRunner

    from scripts.podcast_lib.release import cli
    seen = []

    def spy(state, steps_, ctx, **kw):
        seen.append(ctx.keep_page_body)
        raise ValueError("stop here")
    monkeypatch.setattr(cli, "run_advance", spy)
    monkeypatch.setattr(cli, "_locked", lambda *a, **k: __import__("contextlib").nullcontext((io.ctx, new_state(io), [])))
    runner = CliRunner()
    runner.invoke(cli.app, ["advance", "46", "--keep-page-body"])
    runner.invoke(cli.app, ["advance", "46"])
    assert seen == [True, False]
    assert "--keep-page-body" in runner.invoke(cli.app, ["advance", "--help"]).output


def _deploy_state(io, **facts):
    state = new_state(io, youtube_id="FULL46_abcd", anchor_ready_at=T0.isoformat(), **facts)
    steps.episode_page(io.ctx, state, True)
    return state


def _seq(*values):
    it = iter(values)
    last = [values[-1]]

    def nxt():
        last[0] = next(it, last[0])
        return RunResult(0, last[0], "")
    return nxt


def _git_script(io, *, dirty="?? hugosite/content/episode/episode46.md", behind="0", ahead=("0", "1"), jobs=(),
                branch="main", changed=("hugosite/content/episode/episode46.md",), head="abc"):
    """Every git/aws command a deploy may issue is scripted; anything else fails (FakeIO is strict)."""
    ok = RunResult(0, "", "")
    ahead = (ahead,) if isinstance(ahead, str) else ahead
    io.run_results.update({
        "rev-parse --abbrev-ref HEAD": RunResult(0, branch, ""),
        "git fetch": ok, "git add": ok, "git commit": ok, "git push": ok,
        "git status": RunResult(0, dirty, ""),
        "rev-list --count HEAD..origin/main": RunResult(0, behind, ""),
        "rev-list --count origin/main..HEAD": _seq(*ahead),
        "rev-parse HEAD": RunResult(0, head, ""),
        "--name-only": RunResult(0, "\n".join(changed), ""),
        "list-jobs": RunResult(0, json.dumps({"jobSummaries": list(jobs)}), ""),
        "start-job": RunResult(0, json.dumps({"jobSummary": {"jobId": "101", "status": "PENDING"}}), ""),
    })


def _cmds(io):
    return [" ".join(a) for a in io.ran]


def test_deploy_dry_run_only_reads_git_status_and_names_each_file_with_its_hash(io):
    """Why (W8/N6): the person approves a list of exactly the files a commit would hold, hash included."""
    import hashlib
    state = _deploy_state(io)
    _git_script(io)
    out = steps.site_deploy(io.ctx, state, False)
    page = io.repo / "hugosite/content/episode/episode46.md"
    assert out.status == "blocked_on_user" and "episode46.md" in out.message
    assert hashlib.sha256(page.read_bytes()).hexdigest()[:8] in out.message
    assert all(c[:2] == ["git", "status"] for c in io.ran)          # nothing but a read


def test_deploy_refuses_to_push_when_local_main_is_behind_origin(io):
    state = _deploy_state(io)
    _git_script(io, behind="1")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "behind origin/main" in out.message
    assert not any("git push" in c for c in _cmds(io))


def test_deploy_refuses_to_push_a_backlog_of_unrelated_commits(io):
    """The release may push its own commit, not 146 commits the user never reviewed for push."""
    state = _deploy_state(io)
    _git_script(io, ahead="146")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "146 unpushed commits" in out.message
    assert not any("git push" in c for c in _cmds(io))


def test_deploy_commits_only_episode_paths_pushes_then_waits_for_auto_build(io):
    state = _deploy_state(io)
    _git_script(io)
    out = steps.site_deploy(io.ctx, state, True)
    cmds = _cmds(io)
    commit = next(c for c in cmds if c.startswith("git commit"))
    assert commit.endswith("-- hugosite/content/episode/episode46.md")
    assert "Claude" not in commit and "Co-Authored" not in commit
    assert "git push origin HEAD:main" in cmds
    assert out.status == "waiting" and out.facts["pushed_sha"] == "abc"
    assert not any("start-job" in c for c in cmds)


def test_deploy_starts_a_build_when_auto_build_never_shows_and_does_not_push_twice(io):
    state = _deploy_state(io)
    _git_script(io)
    state.facts.update(steps.site_deploy(io.ctx, state, True).facts)
    io.ran.clear()
    io.clock.tick(200)
    out = steps.site_deploy(io.ctx, state, True)
    cmds = _cmds(io)
    assert not any(c.startswith("git") for c in cmds)
    assert any("start-job --job-type RELEASE" in c for c in cmds)
    assert out.status == "done" and out.facts["amplify_job_id"] == "101"


def test_deploy_adopts_the_auto_build_instead_of_starting_a_second_one(io):
    state = _deploy_state(io)
    job = {"jobId": "100", "status": "RUNNING", "commitId": "abc", "startTime": (T0 + timedelta(seconds=5)).isoformat()}
    _git_script(io, jobs=[job])
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "done" and out.facts["amplify_job_id"] == "100"
    assert not any("start-job" in c for c in _cmds(io))


def test_amplify_wait_maps_job_status_to_done_waiting_failed(io):
    state = new_state(io, amplify_job_id="101")
    def job(status):
        io.run_results["get-job"] = RunResult(0, json.dumps({"job": {"summary": {"status": status, "jobId": "101"}}}), "")
        return steps.wait_amplify_build(io.ctx, state, True)
    assert job("RUNNING").status == "waiting"
    assert job("SUCCEED").status == "done"
    out = job("FAILED")
    assert out.status == "failed" and out.message.startswith("Amplify build: job 101 FAILED") and "console.aws" in out.message


def test_aws_cli_error_surfaces_as_failure_not_as_a_silent_wait(io):
    state = new_state(io, done=("site_deploy",), amplify_job_id="101")
    io.run_results["get-job"] = RunResult(255, "", "ExpiredToken")
    r = advance(state, STEPS, io.ctx, only=["wait_amplify_build"])
    assert r.exit_code == 1 and "ExpiredToken" in r.steps[0]["message"]


# ---- Podtrac verification step ------------------------------------------------------------

def _verify_state(io, ended_ago_s):
    return new_state(io, done=("spotify_publish",), anchor_ready_at=T0.isoformat(),
                     amplify_job_started_at=(T0 + timedelta(minutes=1)).isoformat(),
                     amplify_job_ended_at=(io.clock() - timedelta(seconds=ended_ago_s)).isoformat())


def test_verify_passes_on_fresh_live_feed(io):
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(a)))
    io.run_results["xsltproc"] = RunResult(0, rss(podtrac(a)), "")
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 10), True)
    assert out.status == "done" and "48 items" in out.message


def test_verify_waits_during_cdn_grace_then_fails_naming_amplify(io):
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(anchor_items(BASE))))
    io.run_results["xsltproc"] = RunResult(0, rss(podtrac(a)), "")
    assert steps.verify_podtrac_feed(io.ctx, _verify_state(io, 60), True).status == "waiting"
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 901), True)
    assert out.status == "failed" and out.message.startswith("Amplify build:")


def test_verify_names_xsltproc_when_the_local_transform_fails(io):
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(anchor_items(BASE))))
    io.run_results["xsltproc"] = RunResult(5, "", "compilation error")  # stylesheet error
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 901), True)
    assert out.status == "failed" and out.message.startswith("xsltproc:")


# ---- crash safety: write-ahead marker, attempt record -------------------------------------------

def _spotify_ready(io, **facts):
    state = new_state(io, done=("thumbnails",), publish_at="2027-12-08T10:00", **facts)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    return state


def test_the_start_is_recorded_on_disk_before_the_process_is_spawned(io):
    state = _spotify_ready(io)
    seen = {}
    real_spawn = io.ctx.spawn

    def spy(argv, log, env=None):
        disk = ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir)
        seen["pid"], seen["attempted"] = disk.step("spotify_publish")["pid"], disk.facts.get("spotify_publish_attempted_at")
        return real_spawn(argv, log, env)
    io.ctx.spawn = spy
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert seen["pid"] == steps.UNCONFIRMED and seen["attempted"] == T0.isoformat()


def test_a_crash_between_spawn_and_save_never_leads_to_a_second_publish(io):
    """The window: spawn returned, the process died before the pid was saved. The next tick must not respawn."""
    state = _spotify_ready(io)

    class Crash(BaseException):
        pass
    real_save = ReleaseState.save
    calls = {"n": 0}

    def crash_after_spawn(self):
        calls["n"] += 1
        if io.spawned and calls["n"] > 1:     # the first save is the write-ahead marker
            raise Crash()
        real_save(self)
    ReleaseState.save = crash_after_spawn
    try:
        with pytest.raises(Crash):
            advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    finally:
        ReleaseState.save = real_save
    assert len(io.spawned) == 1
    revived = ReleaseState.load(state.path, [s.name for s in STEPS], io.ctx.grants_dir)      # a new process after the crash
    assert revived.step("spotify_publish")["pid"] == steps.UNCONFIRMED
    r = advance(revived, STEPS, io.ctx, only=["spotify_publish"])
    assert len(io.spawned) == 1                                            # never respawned
    assert r.exit_code == 1 and "verify" in r.steps[0]["message"].lower() and "never confirmed" in r.steps[0]["message"]
    assert "release retry 46 spotify_publish --force" in r.steps[0]["message"]


def test_a_spawn_that_raises_leaves_no_unconfirmed_marker_behind(io):
    state = _spotify_ready(io)

    def broken(argv, log, env=None):
        raise OSError("no such file")
    io.ctx.spawn = broken
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert r.exit_code == 1 and state.step("spotify_publish")["pid"] is None


def test_the_attempt_time_and_log_are_recorded_for_the_retry_guard(io):
    state = _spotify_ready(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert state.facts["spotify_publish_attempted_at"] == T0.isoformat()
    assert state.facts["spotify_publish_log"].endswith("spotify_publish.log")


def test_success_message_comes_from_a_fixed_label_not_from_argv(io):
    state = _spotify_ready(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    io.finish("spotify_publish", 0)
    io.clock.tick(200)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.steps[0]["message"] == "Spotify publish finished"


# ---- publish_at re-check right before the spawn ------------------------------------------------------

def test_a_publish_time_that_slipped_into_the_past_blocks_on_the_user_instead_of_publishing(io):
    state = new_state(io, done=("thumbnails",), publish_at="2026-12-05T14:00+00:00")      # an hour before T0
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert io.spawned == [] and r.exit_code == 5 and r.needs_user == ["publish_at"]


def test_a_past_youtube_time_blocks_but_now_does_not(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="2020-01-01T10:00")
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, "<feed xmlns='http://www.w3.org/2005/Atom'/>")
    r = advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert io.spawned == [] and r.needs_user == ["youtube_publish_at"]
    state.facts["youtube_publish_at"] = "now"      # a new answer: the old approval no longer matches
    io.clock.tick(10)
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert len(io.spawned) == 1 and "--visibility=public" in io.spawned[0]


# ---- argv safety --------------------------------------------------------------------------------------

def test_facts_that_look_like_options_never_reach_a_child_command_line(io):
    state = new_state(io, episode_folder="--evil")
    r = advance(state, STEPS, io.ctx, only=["transcribe"])
    assert io.spawned == [] and r.exit_code == 1 and "safe command-line value" in r.steps[0]["message"]
    state = new_state(io, done=("thumbnails",), youtube_visibility="public --x", youtube_publish_at="now")
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, "<feed xmlns='http://www.w3.org/2005/Atom'/>")
    assert advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"]).exit_code == 1
    assert io.spawned == []


def test_options_are_passed_as_opt_equals_value(io):
    state = new_state(io, episode_folder="/eps/Episode46", transcribe_backend="mlx")
    steps.transcribe(io.ctx, state, True)
    assert io.spawned[0][-2:] == ["/eps/Episode46", "--backend=mlx"] or "--backend=mlx" in io.spawned[0]


# ---- Anchor gate: baseline ---------------------------------------------------------------------------------

def _returning_guest_feed():
    items = anchor_items(BASE)
    items[0] = {"title": "Old chat with Jenny White", "guid": "guid-old-47", "url": items[0]["url"]}  # no number
    return items


def test_a_returning_guests_older_numberless_item_does_not_satisfy_the_anchor_gate(io):
    """The feed has grown (so the count gate is open), yet the only name match is an old baseline item."""
    state = new_state(io, done=("spotify_publish",))
    items = _returning_guest_feed()
    items.insert(0, {"title": "Unrelated bonus episode", "guid": "guid-bonus", "episode": "999", "url": items[0]["url"]})
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(items))
    r = advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    assert r.exit_code == 3 and "anchor_guid" not in state.facts


def test_the_gate_opens_for_a_new_numberless_item_that_is_not_in_the_baseline(io):
    state = new_state(io, done=("spotify_publish",))
    items = _returning_guest_feed()
    items.insert(0, {"title": "Selling to Humans with Jenny White", "guid": "guid-new", "url": items[0]["url"]})
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(items))
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 0
    assert state.facts["anchor_guid"] == "guid-new"


def test_the_gate_also_needs_the_item_count_to_have_grown(io):
    state = new_state(io, done=("spotify_publish",))
    items = anchor_items(BASE - 1, newest=46)            # numbered, but the feed is not longer than the baseline
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(items))
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 3


def test_spotify_probe_uses_the_same_gate_so_an_old_item_does_not_skip_the_publish(io):
    state = new_state(io, done=("thumbnails",), publish_at="2027-12-08T10:00")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(_returning_guest_feed()))
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert len(io.spawned) == 1


def test_without_a_recorded_baseline_only_the_episode_number_matches(io):
    state = new_state(io, done=("spotify_publish",))
    del state.facts["baseline_guids"]
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(_returning_guest_feed()))
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 3


# ---- scheduled publish: timeouts ---------------------------------------------------------------------------------

def test_anchor_wait_for_a_publish_three_days_out_does_not_time_out_on_day_one(io):
    state = new_state(io, done=("spotify_publish",), publish_at=(T0 + timedelta(days=3)).isoformat())
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    io.clock.tick(25 * 3600)                                   # the old 24h-from-first-wait rule would fail here
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 3
    io.clock.tick(3 * 24 * 3600)                               # 24h+ after the scheduled time
    assert advance(state, STEPS, io.ctx, only=["wait_anchor_feed"]).exit_code == 1


def test_youtube_wait_is_measured_from_the_scheduled_time_too(io):
    state = new_state(io, done=("thumbnails", "youtube_publish"),
                      youtube_publish_at=(T0 + timedelta(days=2)).isoformat())
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, "<feed xmlns='http://www.w3.org/2005/Atom'/>")
    advance(state, STEPS, io.ctx, only=["youtube_wait_public"])
    io.clock.tick(7 * 3600)
    assert advance(state, STEPS, io.ctx, only=["youtube_wait_public"]).exit_code == 3


def test_publish_site_scoped_run_waits_while_the_anchor_wait_is_still_waiting(io):
    """--only publish-site must report waiting (exit 3), not blocked (4), behind a waiting dependency."""
    state = new_state(io, done=("spotify_publish",))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(BASE)))
    advance(state, STEPS, io.ctx, only=["wait_anchor_feed"])
    r = advance(state, STEPS, io.ctx, only=["publish-site"])
    assert r.exit_code == 3 and r.wake_in is not None


# ---- youtube ids ---------------------------------------------------------------------------------------------------

def test_a_video_id_that_is_not_11_safe_characters_is_never_accepted(io):
    state = new_state(io, done=("thumbnails", "youtube_publish"), youtube_id='x" ; evil = "1')
    r = advance(state, STEPS, io.ctx, only=["youtube_wait_public"])
    assert r.exit_code == 1 and "not a YouTube video id" in r.steps[0]["message"]


def test_the_watch_link_in_the_yaml_is_parsed_as_a_url_not_by_string_splitting(io):
    meta = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
    meta["episode"]["links"]["youtube_full"] = "https://www.youtube.com/watch?v=FULL46_abcd&t=5s"
    write_meta(io, meta)
    io.urls["https://www.youtube.com/oembed"] = (200, "{}")
    state = new_state(io, done=("thumbnails", "youtube_publish"))
    out = steps.youtube_wait_public(io.ctx, state, True)
    assert out.status == "done" and out.facts["youtube_id"] == "FULL46_abcd"


def test_the_youtube_link_is_written_via_a_fresh_read_so_concurrent_yaml_edits_survive(io):
    state = new_state(io, done=("thumbnails", "youtube_publish"))
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, YT)

    def oembed():
        meta_path = io.repo / "episodes/Episode46/SIB_E46_metadata.yaml"
        edited = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
        edited["episode"]["tagline"] = "edited while we were polling"
        import yaml
        meta_path.write_text(yaml.safe_dump(edited, sort_keys=False))
        return (200, "{}")
    io.urls["https://www.youtube.com/oembed"] = oembed
    steps.youtube_wait_public(io.ctx, state, True)
    text = (io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text()
    assert "edited while we were polling" in text and "youtu.be/FULL46_abcd" in text


# ---- deploy safety ------------------------------------------------------------------------------------------------------

def test_deploy_refuses_when_not_on_the_deploy_branch_and_touches_nothing(io):
    state = _deploy_state(io)
    _git_script(io, branch="feature/x")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "not 'main'" in out.message
    assert not any(c.startswith(("git add", "git commit", "git push", "git fetch")) for c in _cmds(io))


def test_deploy_checks_behind_before_it_commits_anything(io):
    state = _deploy_state(io)
    _git_script(io, behind="2")
    steps.site_deploy(io.ctx, state, True)
    assert not any(c.startswith(("git add", "git commit")) for c in _cmds(io))


def test_deploy_refuses_to_push_an_unrelated_commit_it_did_not_make(io):
    """ahead=1 but HEAD is somebody's commit and the working files are clean: not ours to push."""
    state = _deploy_state(io)
    _git_script(io, dirty="", ahead="1", head="theirs")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "not the commit this release made" in out.message
    assert not any("git push" in c for c in _cmds(io))


def test_deploy_refuses_when_the_push_would_carry_files_outside_the_release_paths(io):
    state = _deploy_state(io)
    _git_script(io, ahead=("1", "2"), changed=("hugosite/content/episode/episode46.md", "scripts/podcast.py"))
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "scripts/podcast.py" in out.message
    assert not any("git push" in c for c in _cmds(io))


@pytest.mark.parametrize("bad", ["hugosite/static/img/episode/Episode46/.env", "hugosite/content/guest/x.pem",
                                 "hugosite/static/credentials.json", "episodes/Episode46/SIB_E46_release_state.json"])
def test_deploy_refuses_secret_or_state_looking_paths(io, bad):
    state = _deploy_state(io)
    _git_script(io, dirty=f"?? {bad}")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "refusing" in out.message
    assert not any(c.startswith(("git add", "git commit", "git push")) for c in _cmds(io))


@pytest.mark.parametrize("slug", ["", "../x", "Jenny White", "a/b"])
def test_a_bad_guest_slug_never_reaches_git(io, slug):
    meta = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
    meta["episode"]["guest"]["slug"] = slug
    write_meta(io, meta)
    state = new_state(io, done=("episode_page", "wait_anchor_feed", "publish_site_assets", "publish_transcript"), youtube_id="FULL46_abcd",
                      anchor_ready_at=T0.isoformat())
    _git_script(io)
    r = advance(state, STEPS, io.ctx, only=["site_deploy"], go=["site_deploy"])
    assert r.exit_code == 1 and not any(c.startswith("git") for c in _cmds(io))


def test_deploy_with_no_site_files_at_all_is_an_error_not_an_empty_commit(io):
    state = new_state(io, youtube_id="FULL46_abcd", anchor_ready_at=T0.isoformat())     # episode page never written
    meta = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
    meta["episode"]["guest"]["slug"] = "nobodyhere"
    write_meta(io, meta)
    _git_script(io)
    with pytest.raises(RuntimeError, match="no site files"):
        steps.site_deploy(io.ctx, state, True)


def test_the_release_commit_is_recorded_before_the_push_so_a_crash_can_resume(io):
    state = _deploy_state(io)
    _git_script(io)

    def crash_on_push():
        raise KeyboardInterrupt()
    io.run_results = {**io.run_results, "git push": crash_on_push}
    with pytest.raises(KeyboardInterrupt):
        steps.site_deploy(io.ctx, state, True)
    assert ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir).facts["release_commit_sha"] == "abc"
    # resume: already committed (clean tree), 1 ahead, HEAD is ours -> push proceeds
    _git_script(io, dirty="", ahead="1")
    io.ran.clear()
    out = steps.site_deploy(io.ctx, ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir), True)
    assert any("git push" in c for c in _cmds(io)) and out.status == "waiting"


# ---- amplify ----------------------------------------------------------------------------------------------------------------

def _wait_job(io, rc=0, stderr="", status="RUNNING"):
    io.run_results["get-job"] = RunResult(rc, json.dumps({"job": {"summary": {"status": status, "jobId": "101"}}})
                                          if rc == 0 else "", stderr)


def test_a_transient_aws_error_waits_and_only_the_fifth_in_a_row_fails(io):
    state = new_state(io, done=("site_deploy",), amplify_job_id="101")
    _wait_job(io, rc=255, stderr="Could not connect to the endpoint URL")
    for i in range(4):
        r = advance(state, STEPS, io.ctx, only=["wait_amplify_build"])
        assert r.exit_code == 3, i
        io.clock.tick(130)
    r = advance(state, STEPS, io.ctx, only=["wait_amplify_build"])
    assert r.exit_code == 1 and "Could not connect" in r.steps[0]["message"]


def test_a_successful_poll_resets_the_transient_error_count(io):
    state = new_state(io, done=("site_deploy",), amplify_job_id="101", amplify_errors=3)
    _wait_job(io, status="RUNNING")
    advance(state, STEPS, io.ctx, only=["wait_amplify_build"])
    assert state.facts["amplify_errors"] == 0


def test_a_missing_aws_binary_fails_at_once_instead_of_waiting(io):
    state = new_state(io, done=("site_deploy",), amplify_job_id="101")
    _wait_job(io, rc=127, stderr="aws: No such file or directory")
    assert advance(state, STEPS, io.ctx, only=["wait_amplify_build"]).exit_code == 1


def test_a_failed_build_names_the_command_that_starts_a_new_one(io):
    state = new_state(io, amplify_job_id="101")
    _wait_job(io, status="FAILED")
    out = steps.wait_amplify_build(io.ctx, state, True)
    assert "release retry 46 site_deploy --force" in out.message


def test_after_a_forced_retry_the_build_that_was_given_up_on_is_not_adopted_again(io):
    state = _deploy_state(io, amplify_excluded_jobs=["100"])
    dead = {"jobId": "100", "status": "RUNNING", "commitId": "abc", "startTime": (T0 + timedelta(seconds=5)).isoformat()}
    _git_script(io, jobs=[dead], dirty="", ahead="0", head="abc")
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "done" and out.facts["amplify_job_id"] == "101"       # a fresh build was started


def test_amplify_start_times_may_be_iso_with_z_or_epoch_milliseconds(io):
    state = _deploy_state(io)
    job = {"jobId": "100", "status": "RUNNING", "commitId": "abc",
           "startTime": int((T0 + timedelta(seconds=5)).timestamp() * 1000)}
    _git_script(io, jobs=[job])
    out = steps.site_deploy(io.ctx, state, True)
    assert out.facts["amplify_job_id"] == "100"
    assert out.facts["amplify_job_started_at"] == (T0 + timedelta(seconds=5)).isoformat()


# ---- verification -------------------------------------------------------------------------------------------------------

def test_a_transient_http_error_after_the_grace_window_is_retried_not_failed(io):
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (503, "")
    state = _verify_state(io, 3600)                  # long past the CDN grace window
    for _ in range(4):
        assert steps.verify_podtrac_feed(io.ctx, state, True).status == "waiting"
        state.facts.update(verify_http_errors=state.facts.get("verify_http_errors", 0) + 1)
    assert steps.verify_podtrac_feed(io.ctx, state, True).status == "failed"


def test_verify_requires_the_canonical_url_as_well_as_the_cache_busted_one(io):
    a = anchor_items(BASE, newest=46)
    good, stale = rss(podtrac(a)), rss(podtrac(anchor_items(BASE)))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL + "?release="] = (200, good)
    io.urls[feed.PODTRAC_RSS_URL] = (200, stale)                  # CloudFront still serves the old file
    io.run_results["xsltproc"] = RunResult(0, good, "")
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 3600), True)
    assert out.status == "failed" and "canonical URL is still stale" in out.message


def test_the_local_transform_runs_without_network_access(io):
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(a)))
    io.run_results["xsltproc"] = RunResult(0, rss(podtrac(a)), "")
    steps.verify_podtrac_feed(io.ctx, _verify_state(io, 10), True)
    assert "--nonet" in next(c for c in io.ran if c[0] == "xsltproc")


def test_a_stale_build_is_reported_as_the_amplify_link_and_names_the_retry(io):
    """Stale-build retry path: build started before the Anchor feed had the episode."""
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(anchor_items(BASE))))
    io.run_results["xsltproc"] = RunResult(0, rss(podtrac(a)), "")
    state = new_state(io, done=("spotify_publish",), anchor_ready_at=T0.isoformat(),
                      amplify_job_started_at=(T0 - timedelta(minutes=5)).isoformat(),
                      amplify_job_ended_at=(io.clock() - timedelta(hours=1)).isoformat())
    out = steps.verify_podtrac_feed(io.ctx, state, True)
    assert out.status == "failed" and "rebuild needed" in out.message and out.message.startswith("Amplify build:")


# ---- missing binaries ---------------------------------------------------------------------------------------------------------

# ---- round 2 ------------------------------------------------------------------------------------------------

def test_an_unusable_xsltproc_is_not_blamed_for_a_stale_live_feed(io):
    """N5: tool missing / timed out / failing for another reason -> the stale feed is the Amplify build's fault."""
    a = anchor_items(BASE, newest=46)
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(podtrac(anchor_items(BASE))))      # live file is stale
    for rc in (127, 124, 6):
        io.run_results["xsltproc"] = RunResult(rc, "", "boom")
        out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 3600), True)
        assert out.status == "failed" and out.message.startswith("Amplify build:"), rc


def test_a_hostile_anchor_feed_never_reaches_xsltproc_and_is_not_written_world_readable(io):
    evil = ('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "x">]><rss><channel><item><title>&a;</title>'
            "</item></channel></rss>")
    assert steps._local_transform(io.ctx, evil) is None
    assert not any(c[0] == "xsltproc" for c in io.ran)
    steps._local_transform(io.ctx, rss(anchor_items(2)))
    f = io.log_dir / "anchor_rss.xml"
    assert oct(f.stat().st_mode & 0o777) == "0o600" and oct(io.log_dir.stat().st_mode & 0o777) == "0o700"


def test_a_crashed_push_does_not_lead_to_a_duplicate_amplify_build(io):
    """N7: pushed_at is recorded before the push; after a crash the auto-build grace window still applies."""
    state = _deploy_state(io)
    _git_script(io)

    def crash_on_push():
        raise KeyboardInterrupt()
    io.run_results = {**io.run_results, "git push": crash_on_push}
    with pytest.raises(KeyboardInterrupt):
        steps.site_deploy(io.ctx, state, True)
    assert ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir).facts["pushed_at"] == io.clock().isoformat()
    # the push actually went through; the next tick finds a clean tree, nothing ahead, no build yet
    _git_script(io, dirty="", ahead="0")
    io.clock.tick(30)
    out = steps.site_deploy(io.ctx, ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir), True)
    assert out.status == "waiting" and not any("start-job" in " ".join(c) for c in io.ran)


def test_pushed_sha_survives_an_amplify_error_after_a_successful_push(io):
    state = _deploy_state(io)
    for dep in ("episode_page", "wait_anchor_feed", "publish_site_assets", "publish_transcript"):
        state.transition(dep, "done", T0)
    _git_script(io)
    io.run_results["list-jobs"] = RunResult(255, "", "ExpiredToken")
    r = advance(state, STEPS, io.ctx, only=["site_deploy"], go=["site_deploy"])
    assert r.exit_code == 1 and "ExpiredToken" in r.steps[0]["message"]
    saved = ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir)
    assert saved.facts["pushed_sha"] == "abc" and saved.facts["pushed_at"]
    assert sum(1 for c in io.ran if c[:2] == ["git", "push"]) == 1


def test_the_push_subset_check_does_not_follow_renames(io):
    state = _deploy_state(io)
    _git_script(io)
    steps.site_deploy(io.ctx, state, True)
    assert any(c[:3] == ["git", "diff", "--no-renames"] for c in io.ran)


def test_an_empty_rc_file_means_the_process_is_still_running_not_failed(io):
    state = _spotify_ready(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    io.log_dir.mkdir(parents=True, exist_ok=True)
    (io.log_dir / "spotify_publish.rc").write_text("")        # the shell created it but has not written yet
    io.clock.tick(200)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.exit_code == 3 and "still running" in r.steps[0]["message"]


def test_site_deploy_with_the_anchor_wait_marked_by_hand_says_what_to_do_not_keyerror(io):
    state = new_state(io, done=("wait_anchor_feed",), youtube_id="FULL46_abcd")      # no anchor_ready_at
    steps.episode_page(io.ctx, state, True)
    _git_script(io)
    out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "failed" and "marked done by hand" in out.message
    assert "retry 46 wait_anchor_feed --force" in out.message
    assert not any(c[0] == "git" for c in io.ran)


def test_an_unsafe_artifacts_base_is_reported_with_the_fix_not_a_traceback(io, tmp_path, monkeypatch):
    base = tmp_path / "unsafe"
    base.mkdir(mode=0o755)
    os.chmod(base, 0o755)
    monkeypatch.setattr(config, "ARTIFACTS_BASE", base)
    state = new_state(io, episode_folder="/eps/Episode46")
    r = advance(state, STEPS, io.ctx, only=["transcribe"])
    assert r.exit_code == 1 and f"chmod 700 {base}" in r.steps[0]["message"]
    assert "retry 46 transcribe" in r.steps[0]["message"] and io.spawned == []


def test_thumbnails_refuse_a_slug_that_is_not_lowercase_alphanumerics(io):
    meta = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
    meta["episode"]["guest"]["slug"] = "--evil"
    write_meta(io, meta)
    r = advance(new_state(io), STEPS, io.ctx, only=["thumbnails"])
    assert r.exit_code == 1 and io.spawned == []


def test_youtube_link_is_written_through_the_locked_yaml_updater(io, monkeypatch):
    from scripts.podcast_lib.release import intake
    calls = []
    real = intake.update_yaml
    monkeypatch.setattr(intake, "update_yaml", lambda p, fn: calls.append(p) or real(p, fn))
    io.urls["https://www.youtube.com/oembed"] = (200, "{}")
    state = new_state(io, youtube_id="FULL46_abcd")
    steps.youtube_wait_public(io.ctx, state, True)
    assert calls and calls[0].name == "SIB_E46_metadata.yaml"


# ---- the real xsltproc (W11) -------------------------------------------------------------------------------

XSL_OK = ('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
          '<xsl:template match="/"><ok/></xsl:template></xsl:stylesheet>')
XSL_UNPARSEABLE = '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:template'
XSL_BAD_XPATH = ('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
                 '<xsl:template match="/"><xsl:value-of select="bad("/></xsl:template></xsl:stylesheet>')


def _real_transform(tmp_path, xsl, xml):
    import shutil

    from scripts.podcast_lib.release import context
    if shutil.which("xsltproc") is None:
        pytest.skip("SKIPPED: xsltproc is not installed, so the real exit-code contract is NOT verified here")
    repo = tmp_path / "xrepo"
    (repo / "hugosite").mkdir(parents=True)
    (repo / "hugosite" / "anchor-podtrac-rss-transform.xsl").write_text(xsl)
    ctx = Context(episode=46, repo=repo, log_dir=tmp_path / "xlogs", now=lambda: T0, http_get=lambda u: (599, ""),
                  run=lambda argv: context.run_command(argv, repo), spawn=None, pid_alive=lambda p: False)
    return steps._local_transform(ctx, xml)


@pytest.mark.real_process
def test_real_xsltproc_a_working_stylesheet_returns_its_output(tmp_path):
    assert "<ok/>" in _real_transform(tmp_path, XSL_OK, "<a/>")


@pytest.mark.parametrize("xsl", [XSL_UNPARSEABLE, XSL_BAD_XPATH])
@pytest.mark.real_process
def test_real_xsltproc_a_broken_stylesheet_is_the_stylesheets_fault(tmp_path, xsl):
    """rc 4 (does not parse) and rc 10 (fails while running) are blamed on the XSL: the empty string."""
    assert _real_transform(tmp_path, xsl, "<a/>") == ""


@pytest.mark.real_process
def test_real_xsltproc_a_malformed_document_is_not_the_stylesheets_fault(tmp_path):
    """rc 6: the live feed is blamed on Amplify, not on a good XSL."""
    assert _real_transform(tmp_path, XSL_OK, "<a><b></a>") is None


# ---- YouTube Studio (browser upload) -------------------------------------------------------------

def test_the_youtube_preview_is_the_upload_a_go_approves(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="unlisted", youtube_publish_at="now")
    msg = steps.youtube_publish(io.ctx, state, False).message
    assert "publish-episode-youtube 46" in msg and "--visibility=unlisted" in msg
    assert msg.split(" | ")[0].endswith("--upload")  # the approval names a real upload, not a dry run
    assert "visibility unlisted" in msg and "publish now" in msg
    assert f"video {state.facts['master_video']}" in msg
    assert "d2/thumbnail-youtube-1920x1080-blue.png" in msg and "0 chapter(s)" in msg


def test_a_scheduled_youtube_video_cannot_be_approved_unless_it_is_public(io):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    state = new_state(io, done=("thumbnails",), youtube_visibility="unlisted", youtube_publish_at="2031-01-01T10:00")
    with pytest.raises(NotReadyToApprove, match="goes public"):
        steps.youtube_publish(io.ctx, state, False)


def test_a_go_starts_the_upload_and_exit_75_is_blocked_on_user_with_the_login_command(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert len(io.spawned) == 1 and "--upload" in io.spawned[0]
    io.finish("youtube_publish", 75)  # the child stopped before any upload: not signed in
    io.clock.tick(200)  # the step is polling every 120 s
    r = advance(state, STEPS, io.ctx, only=["youtube_publish"])
    st = state.step("youtube_publish")
    assert st["status"] == "blocked_on_user" and st.get("needs") == ["youtube_logged_in"]
    assert "python3 -m scripts.podcast_lib.youtube_studio login" in r.steps[0]["message"]
    assert "youtube_logged_in" in r.needs_user
    assert st.get("pid") is None and not state.has_go("youtube_publish")  # the start is not spent by a sign-in gap


def test_exit_76_is_blocked_on_user_about_the_channel(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    io.finish("youtube_publish", 76)
    io.clock.tick(200)
    r = advance(state, STEPS, io.ctx, only=["youtube_publish"])
    assert state.status("youtube_publish") == "blocked_on_user" and "SIB_YOUTUBE_CHANNEL" in r.steps[0]["message"]


def test_any_other_exit_of_the_upload_is_still_a_failure(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    io.finish("youtube_publish", 1)
    io.clock.tick(200)
    advance(state, STEPS, io.ctx, only=["youtube_publish"])
    assert state.status("youtube_publish") == "failed"


# ---- YouTube: fail closed, per-start token, login cache forgotten on a sign-in refusal -----------------

def test_youtube_visibility_and_time_are_never_defaulted(io):
    """Why: a missing answer must not become a silent public video or an immediate publish."""
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    no_vis = new_state(io, done=("thumbnails",), youtube_publish_at="now")
    with pytest.raises(NotReadyToApprove, match="youtube_visibility is not set"):
        steps.youtube_publish(io.ctx, no_vis, False)
    no_time = new_state(io, done=("thumbnails",), youtube_visibility="public")
    with pytest.raises(NotReadyToApprove, match="youtube_publish_at is not set"):
        steps.youtube_publish(io.ctx, no_time, False)


def test_on_the_default_advance_path_a_missing_answer_blocks_and_nothing_starts(io):
    state = new_state(io, done=("thumbnails",), youtube_publish_at="now")   # visibility never answered
    r = advance(state, STEPS, io.ctx, only=["youtube_publish"])
    assert r.steps[0]["status"] == "blocked_on_user" and "youtube_visibility is not set" in r.steps[0]["message"]
    assert io.spawned == []
    go = advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert io.spawned == [] and "youtube_visibility is not set" in go.steps[0]["message"]


def test_a_go_starts_the_child_with_a_fresh_token_and_a_preview_starts_nothing(io):
    """Why (SEC-B): the token goes to the child's spawn env and the grants store (its sha256 only). Nothing repo-side."""
    import hashlib
    import re as _re
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    steps.youtube_publish(io.ctx, state, False)
    assert io.spawned == [] and not any("token" in k for k in state.facts)
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    token = io.spawn_env[0].get("SIB_RELEASE_CHILD", "")
    assert _re.fullmatch(r"[0-9a-f]{32}", token)
    assert not any(token in str(v) for v in state.facts.values())
    record = GrantStore(io.ctx.grants_dir, 46).load()["children"]["go:youtube_publish"]
    assert record["sha256"] == hashlib.sha256(token.encode()).hexdigest()


def test_the_preview_names_the_channel_and_the_publish_instant_in_eastern_and_utc(io, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "d" * 22)
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="2031-01-02T07:00")
    msg = steps.youtube_publish(io.ctx, state, False).message
    assert "publish 2031-01-02 07:00 EST (2031-01-02 12:00 UTC)" in msg
    assert "channel UC" + "d" * 22 in msg
    inputs = steps._youtube_inputs(io.ctx, state)
    assert inputs["youtube_channel"] == "UC" + "d" * 22
    assert inputs["youtube_publish_instant"] == "2031-01-02 07:00 EST (2031-01-02 12:00 UTC)"


@pytest.mark.parametrize("rc", [75, 76])
def test_a_sign_in_refusal_forgets_the_cached_login(io, rc):
    """W2: a 75 or 76 means the cached pass is false; the next intake must check again, not trust it."""
    io.log_dir.mkdir(parents=True, exist_ok=True)
    cache = io.log_dir / "youtube_login_ok.json"
    cache.write_text('{"at": "2026-12-05T10:00:00"}')
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    io.finish("youtube_publish", rc)
    io.clock.tick(200)
    advance(state, STEPS, io.ctx, only=["youtube_publish"])
    assert state.status("youtube_publish") == "blocked_on_user"
    assert not cache.exists(), f"exit {rc} left the cached sign-in in place"


# ---- YouTube: a master video outside episodes/ is uploaded with the intake folder as its --video-root ----

def _outside_video(io, tmp_path, name="Business/Episode46"):
    folder = tmp_path / name
    folder.mkdir(parents=True)
    video = folder / "SIB_E46_Final.mp4"
    video.write_bytes(b"video bytes")
    return folder, video


def test_an_outside_video_is_passed_with_the_intake_folder_as_its_video_root(io, tmp_path):
    folder, video = _outside_video(io, tmp_path)
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(folder),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    msg = steps.youtube_publish(io.ctx, state, False).message
    assert f"--video-root={folder}" in msg and f"--video={video}" in msg
    assert msg.split(" | ")[0].endswith("--upload")
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    argv = io.spawned[-1]
    assert f"--video-root={folder}" in argv and f"--video={video}" in argv
    assert argv.index(f"--video-root={folder}") == argv.index(f"--video={video}") + 1


def test_a_video_inside_episodes_gets_no_video_root_and_its_digest_is_unchanged(io):
    folder = io.repo / "episodes" / "Episode46"
    folder.mkdir(parents=True, exist_ok=True)  # write_meta made it
    video = folder / "SIB_E46_Final.mp4"
    video.write_bytes(b"video bytes")
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(folder),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    msg = steps.youtube_publish(io.ctx, state, False).message
    assert "--video-root" not in msg
    assert "youtube_video_root" not in steps._youtube_inputs(io.ctx, state)


def test_the_video_root_is_part_of_the_approval_digest_for_an_outside_video(io, tmp_path):
    from scripts.podcast_lib.release.advance import approval_digest
    folder, video = _outside_video(io, tmp_path)
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(folder),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    step = next(s for s in STEPS if s.name == "youtube_publish")
    assert steps._youtube_inputs(io.ctx, state)["youtube_video_root"] == str(folder)
    before = approval_digest(step, io.ctx, state)
    state.facts["episode_folder"] = str(folder.parent)  # a wider root that still holds the video: a different approval
    assert steps._youtube_inputs(io.ctx, state)["youtube_video_root"] == str(folder.parent)
    assert approval_digest(step, io.ctx, state) != before


def test_an_outside_video_without_an_episode_folder_is_not_ready_to_approve(io, tmp_path):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    _folder, video = _outside_video(io, tmp_path)
    state = new_state(io, done=("thumbnails",), master_video=str(video),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    state.facts.pop("episode_folder", None)
    with pytest.raises(NotReadyToApprove, match="episode_folder"):
        steps.youtube_publish(io.ctx, state, False)


def test_an_episode_folder_that_is_the_home_directory_is_not_ready_to_approve(io, tmp_path, monkeypatch):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    video = home / "SIB_E46_Final.mp4"
    video.write_bytes(b"video bytes")
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(home),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    with pytest.raises(NotReadyToApprove, match="home directory"):
        steps.youtube_publish(io.ctx, state, False)


def test_a_video_that_is_not_inside_its_episode_folder_is_not_ready_to_approve(io, tmp_path):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    _folder, video = _outside_video(io, tmp_path)
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(elsewhere),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    with pytest.raises(NotReadyToApprove, match="not inside"):
        steps.youtube_publish(io.ctx, state, False)


def test_an_episode_folder_that_is_the_repo_is_refused_loudly_and_no_argv_is_built(io):
    """Why: a root equal to the repo would admit every file in it; the engine must refuse before any argv exists."""
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    video = io.repo / "masters" / "SIB_E46_Final.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"video bytes")
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(io.repo),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    with pytest.raises(NotReadyToApprove, match="contains the repo"):
        steps._video_root_for(io.ctx, state)
    with pytest.raises(NotReadyToApprove, match="contains the repo"):
        steps.youtube_publish(io.ctx, state, False)
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert io.spawned == []


def test_an_episode_folder_inside_the_repo_is_refused_loudly_and_no_argv_is_built(io):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    folder = io.repo / "masters"
    folder.mkdir(parents=True, exist_ok=True)
    video = folder / "SIB_E46_Final.mp4"
    video.write_bytes(b"video bytes")
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(folder),
                      youtube_visibility="unlisted", youtube_publish_at="now")
    with pytest.raises(NotReadyToApprove, match="inside the repo"):
        steps.youtube_publish(io.ctx, state, False)
    advance(state, STEPS, io.ctx, only=["youtube_publish"], go=["youtube_publish"])
    assert io.spawned == []


# ---- generated assets sync (sync_assets) ----------------------------------------------------------------------

@pytest.fixture
def sync(io, monkeypatch, tmp_path):
    return isolate_asset_sync(io, monkeypatch, tmp_path)


def record_sync(monkeypatch, *, raises: Exception | None = None) -> list[tuple[str, bool]]:
    """Replace the sync entry point with a fake that records (episode, go) and optionally fails."""
    calls: list[tuple[str, bool]] = []

    def fake(episode: str, *, go: bool, **_: object) -> None:
        calls.append((episode, go))
        if raises:
            raise raises
    monkeypatch.setattr(asset_sync, "sync_episode", fake)
    return calls


def only_sync(io, state):
    return advance(state, STEPS, io.ctx, only=["sync_assets"])


SYNC_INPUTS = ("thumbnails", "publish_site_assets")


def test_sync_assets_waits_for_its_inputs_and_nothing_waits_for_it():
    """Why: a Drive hiccup must never hold the release. The sync needs the renders (thumbnails) and the site images
    (publish_site_assets), so it runs after both. No step depends on it, so the page, the deploy and the publishes go
    ahead whatever it did. It is last in the table, so a long first sync never delays a publish in the same tick."""
    by = {s.name: s for s in STEPS}
    assert by["sync_assets"].deps == ("thumbnails", "publish_site_assets")
    assert not by["sync_assets"].external and by["sync_assets"].group == "publish-site"
    assert [s.name for s in STEPS][-1] == "sync_assets"
    assert all("sync_assets" not in s.deps for s in STEPS)


def test_the_sync_stays_pending_until_the_site_images_it_runs_after_are_done(io, monkeypatch, sync):
    """Why: ordering after publish_site_assets is a real dependency, so a pending site copy keeps the sync from
    starting (and the sync function is not called)."""
    calls = record_sync(monkeypatch)
    r = only_sync(io, new_state(io, done=("thumbnails",)))
    assert calls == [] and r.steps[0]["status"] == "pending"
    assert "publish_site_assets" in r.steps[0]["message"]


def test_the_sync_is_called_once_per_episode_with_go_and_never_again_once_done(io, monkeypatch, sync):
    """Why: the copy and the upload are one action per episode. The step calls the sync once, for this episode, with
    the go, and a later tick must not call it again once it is done."""
    calls = record_sync(monkeypatch)
    state = new_state(io, done=SYNC_INPUTS)
    assert only_sync(io, state).steps[0]["status"] == "done"
    assert only_sync(io, state).steps[0]["status"] == "done"
    assert calls == [("46", True)]


def test_a_finished_sync_is_recognised_by_the_done_check_and_not_run_again(io, monkeypatch, sync):
    """Why: with the archive and the ledger already matching the generated folder, a fresh state must be marked done
    without the sync being called. Without this check every new tick would re-run the copy and the upload."""
    assert steps.sync_assets(io.ctx, new_state(io, done=SYNC_INPUTS), True).status == "done"
    assert len([w for w in sync.writes() if "--upload" in w]) == 4   # the four generated files, uploaded once
    calls = record_sync(monkeypatch)
    sync.calls.clear()
    assert only_sync(io, new_state(io, done=SYNC_INPUTS)).steps[0]["status"] == "done"
    assert calls == [] and sync.calls == []


def test_a_second_real_run_uploads_nothing_and_asks_drive_nothing(io, sync):
    """Why: the ledger holds every file, so a rerun is free: no copy, no upload, no Drive call."""
    state = new_state(io, done=SYNC_INPUTS)
    assert steps.sync_assets(io.ctx, state, True).status == "done"
    sync.calls.clear()
    assert steps.sync_assets(io.ctx, state, True).status == "done"
    assert sync.calls == []


def test_the_done_check_reopens_when_a_render_changes_or_an_archive_copy_goes(io, tmp_path, sync):
    """Why: done means nothing is left to copy or upload. A re-rendered cover, or a deleted archive copy, must reopen
    the step, and the next run must bring both back in line."""
    state = new_state(io, done=SYNC_INPUTS)
    steps.sync_assets(io.ctx, state, True)
    assert steps._sync_done(io.ctx, state).status == "done"
    (io.repo / "design/generated/Episode46/w1/podcast-cover-3000x3000.png").write_bytes(b"re-rendered")
    assert steps._sync_done(io.ctx, state) is None
    assert steps.sync_assets(io.ctx, state, True).status == "done"   # updates that Drive file in place
    assert steps._sync_done(io.ctx, state).status == "done"
    (tmp_path / "archive/Episode46/generated/d2/thumbnail-youtube-1920x1080-blue.png").unlink()
    assert steps._sync_done(io.ctx, state) is None


@pytest.mark.parametrize("link", ["local_copy", "drive_auth", "drive_folder", "drive_upload:d2/", "verify:w1/",
                                  "ledger"])
def test_a_broken_link_fails_the_step_and_names_that_link(io, monkeypatch, tmp_path, sync, link):
    """Why: a Drive problem must be loud and say which link broke, so the person knows what to fix. Each link is broken
    for real here (a symlink in the source, a refused login, a folder that cannot be read, a failed upload, a wrong
    md5 back from Drive, a ledger that cannot be written)."""
    state = new_state(io, done=SYNC_INPUTS)  # writes the generated files the links below point into
    gen = io.repo / "design/generated/Episode46"
    if link == "local_copy":
        (gen / "d2/link.png").symlink_to(gen / "d2/podcast-cover-3000x3000-blue.png")
    elif link == "drive_auth":
        sync.fail_next.append(("drive files get", "401 invalid credentials"))
    elif link == "drive_folder":
        sync.fail_next.append(("drive files list", "400 bad request"))
    elif link == "drive_upload:d2/":
        sync.fail_names.add("thumbnail-youtube-1920x1080-blue.png")
    elif link == "verify:w1/":
        sync.corrupt_names.add("profilepic-instagram-320x320.png")
    else:
        def broken(folder, data):
            raise OSError("disk full")
        monkeypatch.setattr(asset_sync, "write_ledger", broken)
    r = only_sync(io, state)
    assert r.steps[0]["status"] == "failed" and r.exit_code == 1
    assert link in r.steps[0]["message"], r.steps[0]["message"]


def test_a_failed_sync_holds_neither_the_deploy_nor_the_other_steps_and_stays_in_the_report(io, monkeypatch, sync):
    """Why: the Drive copy is a backup. A broken link must be reported loudly, and the deploy must still go out.
    The final report keeps the failure (exit 1), so nobody reads the release as clean."""
    record_sync(monkeypatch, raises=asset_sync.SyncFailed("drive_upload:d2/thumbnail-youtube-1920x1080-blue.png",
                                                          "400 bad request"))
    state = _deploy_state(io)
    for name in ("thumbnails", "episode_page", "wait_anchor_feed", "publish_site_assets", "publish_transcript"):
        state.transition(name, "done", T0)
    state.save()
    _git_script(io)
    r = advance(state, STEPS, io.ctx, only=["sync_assets", "site_deploy"], go=["site_deploy"])
    rows = {row["step"]: row for row in r.steps}
    assert rows["sync_assets"]["status"] == "failed"
    assert "drive_upload:d2/thumbnail-youtube-1920x1080-blue.png" in rows["sync_assets"]["message"]
    assert rows["site_deploy"]["status"] != "pending" and "sync_assets" not in rows["site_deploy"]["message"]
    assert any("git push" in c for c in _cmds(io))
    assert r.exit_code == 1


def test_a_busy_sync_lock_is_a_wait_not_a_broken_link(io, monkeypatch, sync):
    """Why: another asset sync holding the run lock is not a fault. The step waits and tries again."""
    record_sync(monkeypatch, raises=asset_sync.SyncBusy("another asset sync is running"))
    r = only_sync(io, new_state(io, done=SYNC_INPUTS))
    assert r.steps[0]["status"] == "waiting" and r.exit_code == 3


def test_the_sync_describes_and_never_acts_without_a_go(io, monkeypatch, sync):
    """Why: the engine calls a step with go=False only to describe it. That must never copy or upload."""
    calls = record_sync(monkeypatch)
    out = steps.sync_assets(io.ctx, new_state(io, done=SYNC_INPUTS), False)
    assert calls == [] and out.message


PLAN_REFUSALS = [("missing", "plan"), ("no_files", "plan"), ("archive_symlink", "local_copy"),
                 ("bad_ledger", "plan"), ("bad_drive_root", "plan")]


@pytest.mark.parametrize("case, link", PLAN_REFUSALS)
def test_a_planning_refusal_names_its_link_and_shows_no_absolute_path(io, monkeypatch, tmp_path, sync, case, link):
    """Why: a refusal from the planning checks stops the step before any write. It must name its link (`plan`, or
    `local_copy` for a link in the archive) so the person knows what to fix. It must not print an absolute path from
    this machine into `status`: paths appear only relative to the generated folder or the archive."""
    archive_episode = tmp_path / "archive" / "Episode46"
    if case == "missing":
        state = new_state(io, done=SYNC_INPUTS, media=False)         # no generated folder at all
    elif case == "no_files":
        state = new_state(io, done=SYNC_INPUTS, media=False)
        (io.repo / "design/generated/Episode46").mkdir(parents=True)  # present but empty
    elif case == "archive_symlink":
        state = new_state(io, done=SYNC_INPUTS)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        archive_episode.parent.mkdir(parents=True)
        archive_episode.symlink_to(elsewhere, target_is_directory=True)
    elif case == "bad_ledger":
        state = new_state(io, done=SYNC_INPUTS)
        path = asset_sync.ledger_path("Episode46")
        asset_sync.private_dir(path.parent)
        path.write_text("{not json")
        path.chmod(0o600)
    else:
        state = new_state(io, done=SYNC_INPUTS)
        monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, "not a folder id!")
    r = only_sync(io, state)
    msg = r.steps[0]["message"]
    assert r.steps[0]["status"] == "failed" and r.exit_code == 1, msg
    assert msg.startswith(f"sync-assets: {link}: "), msg
    assert str(tmp_path) not in msg, msg


# ---- characterization: the lock, the state migration and the planning-only call ------------------------------
# These pass on the code as it is. Each one is mutation-checked: a change that breaks what it names must fail it.

def test_real_lock_contention_is_a_wait_and_the_step_is_never_recorded_as_done(io, monkeypatch, sync):
    """Why: the run lock is the one thing that stops two uploads at once. When another sync really holds it, the engine
    must wait (exit 3), never report a failure, and never record the step done. This holds the real flock from a second
    open file, not a fake."""
    holder_dir = asset_sync.private_dir(asset_sync._state_dir())
    holder = os.open(holder_dir / "asset-sync.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(asset_sync.SyncBusy):
            with asset_sync.run_lock():
                pass
        state = new_state(io, done=SYNC_INPUTS)
        r = only_sync(io, state)
        assert r.steps[0]["status"] == "waiting" and r.exit_code == 3, r.steps[0]["message"]
        assert "another asset sync" in r.steps[0]["message"]
        assert state.status("sync_assets") == "waiting"
        assert sync.calls == [] and not asset_sync.ledger_path("Episode46").exists()
    finally:
        os.close(holder)


def test_a_state_file_from_before_the_step_gets_it_pending_and_it_runs_once_its_inputs_are_done(io, monkeypatch, sync):
    """Why: Episode 46 is mid-release and its state file predates sync_assets. Loading it must add the step as pending
    (not missing, not done), and the step must then run once its inputs are done. Otherwise that episode is silently
    never synced."""
    state = new_state(io, done=("thumbnails",))
    raw = json.loads(state.path.read_text())
    del raw["steps"]["sync_assets"]
    state.path.write_text(json.dumps(raw))
    loaded = ReleaseState.load(state.path, [s.name for s in STEPS], grants_dir=io.ctx.grants_dir)
    assert loaded.status("sync_assets") == "pending"
    loaded.transition("publish_site_assets", "done", T0)
    loaded.save()
    calls = record_sync(monkeypatch)
    r = advance(loaded, STEPS, io.ctx, only=["sync_assets"])
    assert calls == [("46", True)] and r.steps[0]["status"] == "done"


def test_a_planning_only_call_copies_uploads_and_writes_nothing(io, tmp_path, sync):
    """Why: `go=False` is the describe path. It plans and returns. A version that acted without the go would turn every
    dry run into a real copy and upload, with no person having asked for one."""
    new_state(io, done=SYNC_INPUTS)
    plan = asset_sync.sync_episode("46", go=False)
    assert len(plan.sources) == 4 and len(plan.copies) == 4
    assert sync.calls == [] and not (tmp_path / "archive").exists()
    assert not asset_sync.ledger_path("Episode46").exists()


# ---- --headed never reaches the unattended engine ---------------------------------------------

def test_the_engine_never_passes_headed_to_the_publish_command(io):
    """Why: the engine runs unattended; a visible window is for a person watching, never for an engine run."""
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    steps.youtube_publish(io.ctx, state, True)
    assert io.spawned, "the step did not spawn anything"
    assert not any("headed" in a for a in io.spawned[-1])


def test_the_real_spawn_drops_the_headed_switch_from_the_child_environment(tmp_path, monkeypatch):
    """Why: the owner's shell may export SIB_YOUTUBE_HEADED=1. The engine's child must not inherit it."""
    from scripts.podcast_lib import youtube_studio
    from scripts.podcast_lib.release import context as release_context
    seen: dict = {}

    class FakePopen:
        pid = 4242

        def __init__(self, argv, **kw) -> None:
            seen.update(kw)
    monkeypatch.setattr(release_context.subprocess, "Popen", FakePopen)
    monkeypatch.setenv(youtube_studio.HEADED_ENV, "1")
    ctx = release_context.real_context(46, repo=tmp_path)
    ctx.spawn(["python3", "podcast.py", "publish-episode-youtube", "46", "--upload"],
              tmp_path / "logs" / "youtube_publish.log", {youtube_studio.RELEASE_CHILD_ENV: "0" * 32})
    assert youtube_studio.HEADED_ENV not in seen["env"]
    assert seen["env"][youtube_studio.RELEASE_CHILD_ENV] == "0" * 32  # the one token still gets through


def test_the_engine_never_uses_resume_mode(io):
    """Why: resume edits an existing draft by hand-picked id. The unattended engine never starts it."""
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    steps.youtube_publish(io.ctx, state, True)
    assert io.spawned and not any("resume" in a for a in io.spawned[-1])
