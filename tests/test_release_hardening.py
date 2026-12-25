"""Final hardening pass on the release engine: what a go binds to, single-use grants, redaction bounds,
retro bookkeeping, repo lock, stale references. Each test says why the behaviour matters."""
from __future__ import annotations

import json
import os
import re
import stat
import time
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import config
from scripts.podcast_lib.release import amplify, events, feed, grants, retro, steps
from scripts.podcast_lib.release.advance import (EXIT_WAITING, Outcome, Step, advance, approval_digest,
                                                 grant_steps, stale_grants)
from scripts.podcast_lib.release.context import RunResult
from scripts.podcast_lib.release.grants import GrantError, GrantStore, RetroLedger
from scripts.podcast_lib.release.redact import redact
from scripts.podcast_lib.release.state import ReleaseState, lock, state_path
from tests.release_fakes import META, T0, FakeIO, anchor_items, new_state, rss, write_meta

STEPS = steps.build_steps()
BY = {s.name: s for s in STEPS}
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    write_meta(io)
    return io


def spotify_state(io, **facts):
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(47)))
    return new_state(io, done=("thumbnails",), publish_at="2031-01-01T10:00", show_notes_confirmed="yes", **facts)


def fill_links(io):
    _mutate_yaml(io, lambda m: m["episode"]["links"].update(
        youtube_full="https://youtu.be/AAAAAAAAAAA", spotify="https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"))


def ready_state(io, step):
    """A state in which `step` can be previewed: its dependencies done, its media and links in place."""
    if step == "youtube_publish":  # fail-closed: visibility and time must be answered, never defaulted
        return new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    return new_state(io, done=("thumbnails",))


def deploy_state(io, **facts):
    state = new_state(io, done=("episode_page", "wait_anchor_feed", "publish_site_assets", "publish_transcript"), youtube_id="FULL46_abcd",
                      anchor_ready_at=T0.isoformat(), **facts)
    page = io.repo / "hugosite/content/episode/episode46.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text('+++\nyoutube = "FULL46_abcd"\n+++\n')
    return state


def digest(io, state, name):
    return approval_digest(BY[name], io.ctx, state)


# ---- C2: the interpreter is not part of an approval --------------------------------------------------------

def test_the_interpreter_path_is_not_part_of_what_a_go_approves(io, monkeypatch):
    """Why: sys.executable differs between the terminal that approved and the session that runs; a venv
    switch must not void a grant (nor let the digest depend on a path the person never read)."""
    state = spotify_state(io)
    monkeypatch.setattr(steps, "PY", "/old/venv/bin/python3")
    shown = steps.spotify_publish(io.ctx, state, False).message
    grant_steps(state, STEPS, io.ctx, ["spotify_publish"])
    monkeypatch.setattr(steps, "PY", "/new/venv/bin/python3")
    assert stale_grants(state, STEPS, io.ctx) == {}
    advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert io.spawned and io.spawned[0][0] == "/new/venv/bin/python3"      # runs with the REAL interpreter
    assert "/old/" not in shown and shown.startswith("python3 podcast.py")


# ---- N2: the digest covers what the child reads ----------------------------------------------------------

def _mutate_yaml(io, fn):
    p = io.repo / "episodes/Episode46/SIB_E46_metadata.yaml"
    meta = yaml.safe_load(p.read_text())
    fn(meta)
    p.write_text(yaml.safe_dump(meta, sort_keys=False))


def _write_thumbs(io, text="a"):
    d = io.repo / "design/generated/Episode46"
    for rel in ("d2/thumbnail-youtube-1920x1080-blue.png", "d2/podcast-cover-3000x3000-blue.png",
                "w1/podcast-cover-3000x3000.png"):
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    return d


MUTATIONS = {
    "an episode field the old list did not cover": lambda io, st: _mutate_yaml(
        io, lambda m: m["episode"].__setitem__("links_mentioned", ["https://evil.example"])),
    "the guest block": lambda io, st: _mutate_yaml(
        io, lambda m: m["episode"]["guest"].__setitem__("bio", "something else")),
    "chapters": lambda io, st: _mutate_yaml(io, lambda m: m.__setitem__("chapters", [{"t": "0:00", "title": "x"}])),
    "templates": lambda io, st: _mutate_yaml(io, lambda m: m.__setitem__("templates", {"x": "y"})),
    # adds a key and keeps the required links: a socials preview refuses an empty link before it digests
    "episode links": lambda io, st: _mutate_yaml(io, lambda m: m["episode"]["links"].update(extra="https://x.example/a")),
    "the thumbnail": lambda io, st: (_write_thumbs(io, "b")),
    "the cover": lambda io, st: (io.repo / "design/generated/Episode46/d2/podcast-cover-3000x3000-blue.png"
                                 ).write_text("different cover"),
}


@pytest.mark.parametrize("what", sorted(MUTATIONS))
@pytest.mark.parametrize("step", ["youtube_publish", "spotify_publish"])
def test_the_digest_covers_the_whole_yaml_and_the_media_files(io, what, step):
    """Why: a child re-reads the YAML and the files itself; anything it reads that changed after the
    approval is something the person did not approve."""
    state = ready_state(io, step)
    _write_thumbs(io)
    before = digest(io, state, step)
    MUTATIONS[what](io, state)
    assert digest(io, state, step) != before


def test_the_master_video_is_fingerprinted_by_size_mtime_and_both_ends(io, tmp_path):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    folder = tmp_path / "ep"
    folder.mkdir()
    big = folder / "ep.mp4"
    big.write_bytes(b"a" * (3 * 1024 * 1024))
    state.facts["master_video"] = str(big)
    state.facts["episode_folder"] = str(folder)  # intake always sets the folder with the video
    d0 = digest(io, state, "youtube_publish")
    st = big.stat()
    data = bytearray(big.read_bytes())
    data[10] ^= 1                                    # first MB, same size, same mtime
    big.write_bytes(bytes(data))
    os.utime(big, ns=(st.st_atime_ns, st.st_mtime_ns))
    d1 = digest(io, state, "youtube_publish")
    data[-10] ^= 1                                   # last MB
    big.write_bytes(bytes(data))
    os.utime(big, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert len({d0, d1, digest(io, state, "youtube_publish")}) == 3


def test_the_deploy_digest_covers_the_amplify_target(io, monkeypatch):
    """Why (N10): the same files pushed to another app/region/profile are a different deploy."""
    state = deploy_state(io)
    io.run_results["git status"] = RunResult(0, "", "")
    d0 = digest(io, state, "site_deploy")
    monkeypatch.setenv("SIB_AMPLIFY_PROFILE", "other-profile")
    d1 = digest(io, state, "site_deploy")
    monkeypatch.setattr(amplify, "REGION", "eu-west-1")
    monkeypatch.setattr(amplify, "APP_ID", "other")
    assert len({d0, d1, digest(io, state, "site_deploy")}) == 3


def test_the_deploy_digest_hashes_only_files_a_commit_would_hold_and_never_ds_store(io):
    """Why (W8): an unrelated .DS_Store appearing must not void a grant; an edit to a file to be committed must."""
    state = deploy_state(io)
    page = io.repo / "hugosite/content/episode/episode46.md"
    page.write_text('+++\nyoutube = "FULL46_abcd"\n+++\nv1')
    status = {"out": "?? hugosite/content/episode/episode46.md\n"}
    io.run_results["git status"] = lambda: RunResult(0, status["out"], "")
    d0 = digest(io, state, "site_deploy")
    (page.parent / ".DS_Store").write_text("junk")
    status["out"] += "?? hugosite/content/episode/.DS_Store\n"
    assert digest(io, state, "site_deploy") == d0
    page.write_text('+++\nyoutube = "FULL46_abcd"\n+++\nv2')
    assert digest(io, state, "site_deploy") != d0


# ---- N3: a grant is spent by the start ----------------------------------------------------------------------

def test_a_grant_is_spent_when_the_step_starts_and_a_hand_reset_does_not_republish(io):
    """Why: an agent that edits the state file back to pending must not get a second publish from the
    first approval."""
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert len(io.spawned) == 1 and not state.grants.has("spotify_publish")
    st = state.step("spotify_publish")
    st.update(status="pending", pid=None)                                  # the hand edit
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert len(io.spawned) == 1 and r.needs_user == ["go_spotify_publish"]
    # a reset that keeps the recorded pid cannot spawn either: the recorded start is reported on
    st.update(status="pending", pid=1001)
    advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert len(io.spawned) == 1


def test_a_waiting_step_that_never_started_still_has_its_digest_checked(io):
    """Why: 'in flight' comes from pid + attempt time, not from status; status=waiting is one hand-edit away."""
    state = spotify_state(io)
    grant_steps(state, STEPS, io.ctx, ["spotify_publish"])
    state.facts["publish_at"] = "2032-02-02T10:00"                         # what was approved is no longer this
    state.step("spotify_publish").update(status="waiting", next_check_at=None)
    advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert io.spawned == []


def test_a_started_step_keeps_polling_without_a_grant(io):
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    assert state.started("spotify_publish") and not state.grants.has("spotify_publish")
    io.clock.tick(200)
    r = advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert r.exit_code == EXIT_WAITING and state.status("spotify_publish") == "running"


def test_a_spent_go_does_not_show_up_as_open_in_intake(io):
    from scripts.podcast_lib.release import intake
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    rows = {r["key"]: r for r in intake.checklist(io.ctx, state)}
    assert rows["go_spotify_publish"]["status"] == "ok"


# ---- N4 / W2: grants location and read-only load ---------------------------------------------------------------

def test_no_environment_variable_can_move_the_grants_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("SIB_RELEASE_GRANTS_DIR", str(tmp_path / "elsewhere"))
    assert grants.default_dir() == Path.home() / ".cache" / "sib-release"
    assert "SIB_RELEASE_GRANTS_DIR" not in (REPO / "scripts/podcast_lib/release/grants.py").read_text().split(
        '"""', 2)[2].replace("override", "")


def test_loading_grants_creates_nothing_and_touches_no_modes(tmp_path, monkeypatch):
    d = tmp_path / "g"
    assert GrantStore(d, 46).load()["grants"] == {} and not d.exists()
    d.mkdir(mode=0o700)
    calls = []
    real = os.chmod
    monkeypatch.setattr(os, "chmod", lambda *a, **k: calls.append(a) or real(*a, **k))
    GrantStore(d, 46).load()
    assert calls == [] and os.listdir(d) == []


@pytest.mark.parametrize("body", ["[1]", '"x"', "null", '{"grants": [], "token": null}', '{"grants": {"a": 1}}',
                                  '{"grants": {}, "token": 5}'])
def test_a_grants_file_of_the_wrong_shape_fails_closed_with_a_clean_error(tmp_path, body):
    d = tmp_path / "g"
    d.mkdir(mode=0o700)
    f = d / "Episode46.grants.json"
    f.write_text(body)
    f.chmod(0o600)
    with pytest.raises(GrantError):
        GrantStore(d, 46).load()


def test_a_grant_error_is_not_turned_into_a_failed_step(io):
    state = spotify_state(io)
    g = io.ctx.grants_dir
    g.mkdir(parents=True, mode=0o700)
    (g / "Episode46.grants.json").write_text("[]")
    (g / "Episode46.grants.json").chmod(0o600)
    with pytest.raises(GrantError):
        advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert state.status("spotify_publish") == "pending"


# ---- N10: retro ledger and events -------------------------------------------------------------------------------

def test_the_retro_ledger_recomputes_the_whole_chain(tmp_path):
    led = RetroLedger(tmp_path / "g", 46)
    for i in range(3):
        led.append(i + 1, f"sha{i}", T0)
        led.close()
    f = tmp_path / "g" / "Episode46.retro.json"
    data = json.loads(f.read_text())
    data["chain"][0]["sha"] = "forged"                          # an early link, not the tip
    f.write_text(json.dumps(data))
    f.chmod(0o600)
    with pytest.raises(GrantError, match="broken at generation 1"):
        led.load()


def test_events_refuse_to_follow_a_symlink(tmp_path):
    real = tmp_path / "real.jsonl"
    real.write_text("")
    real.chmod(0o600)
    link = tmp_path / "e.jsonl"
    link.symlink_to(real)
    with pytest.raises(OSError):
        events.append(link, 46, T0, "tick", exit_code=0, only=[])
    assert real.read_text() == ""


# ---- W1: --go all, missing inputs ----------------------------------------------------------------------------------

def test_a_grant_is_refused_while_required_inputs_are_missing(io):
    """Why: approving `--publish-at=?` approves a placeholder, not the real command."""
    state = new_state(io, done=("thumbnails",))
    res = grant_steps(state, STEPS, io.ctx, ["spotify_publish"],
                      missing=lambda step: ["publish_at", "go_spotify_publish"])
    assert res.granted == [] and "publish_at" in res.problems["spotify_publish"]
    assert "go_spotify_publish" not in res.problems["spotify_publish"]
    assert not state.grants.has("spotify_publish")


def test_go_all_grants_the_steps_it_can_and_reports_the_rest(io):
    def one_breaks(ctx, state, go):
        if not go:
            raise RuntimeError("cannot preview")
        return Outcome("done")
    table = [Step("a", "g", lambda c, s, go: Outcome("blocked_on_user", "do a") if not go else Outcome("done"),
                  external=True),
             Step("b", "g", one_breaks, external=True),
             Step("c", "g", lambda c, s, go: Outcome("blocked_on_user", "do c") if not go else Outcome("done"),
                  external=True)]
    state = ReleaseState.new(io.repo / "s.json", 46, ["a", "b", "c"], T0, grants_dir=io.ctx.grants_dir)
    res = grant_steps(state, table, io.ctx, ["all"])
    assert res.granted == ["a", "c"] and "cannot preview" in res.problems["b"]
    assert sorted(state.grants.granted()) == ["a", "c"]


def test_go_all_does_not_grant_a_step_that_already_started_or_finished(io):
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    res = grant_steps(state, STEPS, io.ctx, ["all"])
    assert "spotify_publish" not in res.granted and not state.grants.has("spotify_publish")
    named = grant_steps(state, STEPS, io.ctx, ["spotify_publish"])
    assert "already started" in named.problems["spotify_publish"]


# ---- W5 / cadence ------------------------------------------------------------------------------------------------------

def test_a_scoped_run_names_a_pending_dependency_it_does_not_run_and_exits_3(tmp_path):
    table = [Step("a", "g1", lambda c, s, go: Outcome("done")),
             Step("b", "g2", lambda c, s, go: Outcome("done"), deps=("a",))]
    io = FakeIO(tmp_path)
    state = ReleaseState.new(tmp_path / "s.json", 46, ["a", "b"], T0, grants_dir=io.ctx.grants_dir)
    r = advance(state, table, io.ctx, only=["g2"])
    assert r.exit_code == 3 and "a" in r.note and "full `advance`" in r.note
    assert "run the full advance" in r.steps[0]["message"]
    assert advance(state, table, io.ctx).exit_code == 0           # the full run does what the scoped one could not


def test_waiting_only_for_a_go_polls_every_5_minutes_other_questions_every_30(tmp_path):
    """Why: a person is expected to approve soon after the dry-run; other questions can take a day."""
    go_only = [Step("p", "g", lambda c, s, go: Outcome("blocked_on_user", "x") if not go else Outcome("done"),
                    external=True)]
    io = FakeIO(tmp_path)
    state = ReleaseState.new(tmp_path / "s.json", 46, ["p"], T0, grants_dir=io.ctx.grants_dir)
    assert advance(state, go_only, io.ctx).wake_in == 300
    state2 = ReleaseState.new(tmp_path / "s2.json", 46, ["p"], T0, grants_dir=io.ctx.grants_dir)
    r = advance(state2, go_only, io.ctx, missing=lambda step: ["tagline"])
    assert r.needs_user == ["go_p", "tagline"] and r.wake_in == 1800


# ---- W10: one git-writing release at a time -------------------------------------------------------------------------

def test_site_deploy_waits_while_another_release_holds_the_repo_lock(io):
    """Why: two episodes committing/pushing from one checkout at once would mix their commits."""
    state = new_state(io, youtube_id="FULL46_abcd", anchor_ready_at=T0.isoformat())
    steps.episode_page(io.ctx, state, True)
    with lock(io.ctx.grants_dir / "repo"):
        # the lock lives next to the grants, in a private directory
        pass
    io.ctx.grants_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock(io.ctx.grants_dir / "repo"):
        out = steps.site_deploy(io.ctx, state, True)
    assert out.status == "waiting" and "another release" in out.message
    assert not any(c[:2] == ["git", "push"] for c in io.ran) and not any(c[:2] == ["git", "add"] for c in io.ran)
    assert not state.facts.get("pushed_at") and not state.step("site_deploy").get("pid")


def test_site_deploy_spends_its_go_at_the_first_outside_effect(io):
    state = new_state(io, youtube_id="FULL46_abcd", anchor_ready_at=T0.isoformat())
    steps.episode_page(io.ctx, state, True)
    state.grant_go(["site_deploy"], {"site_deploy": "x"}, T0)
    ok = RunResult(0, "", "")
    io.run_results.update({
        "rev-parse --abbrev-ref HEAD": RunResult(0, "main", ""), "git fetch": ok, "git add": ok, "git commit": ok,
        "git status": RunResult(0, "?? hugosite/content/episode/episode46.md\n", ""),
        "rev-list --count HEAD..origin/main": RunResult(0, "0", ""),
        "rev-list --count origin/main..HEAD": RunResult(0, "1", ""), "rev-parse HEAD": RunResult(0, "abc", ""),
        "diff --no-renames": RunResult(0, "hugosite/content/episode/episode46.md", ""),
        "git push": lambda: (_ for _ in ()).throw(RuntimeError("stop here")),
        "list-jobs": RunResult(0, "{}", "")})
    state.facts["release_commit_sha"] = "abc"
    with pytest.raises(RuntimeError):
        steps.site_deploy(io.ctx, state, True)
    assert not state.grants.has("site_deploy")                       # spent before the push
    assert state.started("site_deploy") and state.facts["pushed_at"]


# ---- W7: stale command references ----------------------------------------------------------------------------------------

def test_no_file_still_tells_anyone_to_run_the_unregistered_podcast_release_command():
    """Why: `release` is not registered in podcast.py; an instruction that does not run wastes a release."""
    pat = re.compile(r"podcast(?:\.py)? release")
    files = [*REPO.glob(".claude/skills/sib-*/SKILL.md"), REPO / "docs/superpowers/plans/2026-12-05-sib-release-automation.md",
             *(REPO / "scripts/podcast_lib/release").glob("*.py")]
    hits = [f"{f.relative_to(REPO)}:{i}" for f in files for i, line in enumerate(f.read_text().splitlines(), 1)
            if pat.search(line)]
    assert hits == []


# ---- N8: redaction ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,gone", [
    ("{'token': 'abc12345'}", "abc12345"), ('{"api_key":"abc12345"}', "abc12345"),
    ("run --token abc12345 now", "abc12345"), ("--password=hunter22", "hunter22"),
    ("curl --secret s3cr3tvalue", "s3cr3tvalue"), ("--api-key k3yvalue99", "k3yvalue99"),
    ("Cookie: sid=abc123; other=zzz999", "abc123"), ("Set-Cookie: session=abc123xyz", "abc123xyz"),
    ("SESSION_ID=abc123456", "abc123456"), ("webhook SIGNATURE=deadbeef01", "deadbeef01"),
    ("X-Api-Key: zzzz1234", "zzzz1234"), ("Authorization: Bearer abc.def-123", "abc.def-123"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"), ("Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("the api key 0123456789abcdef0123456789abcdef0123", "0123456789abcdef0123456789abcdef0123"),
    ("password: hunter22", "hunter22"),
])
def test_redaction_catches_the_shapes_secrets_really_take(text, gone):
    assert gone not in redact(text) and "<redacted>" in redact(text)


@pytest.mark.parametrize("text", [
    "token: expired", "Invalid token", "basic understanding of bearer tokens", "Basic Understanding",
    "commit 3f2a9c1b8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a landed", "the session was fine", "secret sauce",
    "sha256 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
])
def test_redaction_leaves_ordinary_prose_and_commit_shas_alone(text):
    assert redact(text) == text


def test_a_300_kb_note_is_redacted_quickly_and_is_cut_to_a_bounded_size():
    """Why: the patterns run on every history entry and event; a huge or hostile note must not stall a tick."""
    hostile = "token " * 50_000 + "TOKEN=" + " " * 100_000 + "x-" * 50_000
    t0 = time.monotonic()
    out = redact(hostile)
    assert time.monotonic() - t0 < 1.0 and len(out) < 5000 and out.endswith("[truncated]")
    assert redact("a" * 300_000) != "" and redact("token=abc" + "y" * 300_000).startswith("token=<redacted>")


# ---- grants file permissions -------------------------------------------------------------------------------------------------

def test_grants_files_are_0600_in_a_0700_directory(tmp_path):
    s = GrantStore(tmp_path / "g", 46)
    s.grant("x", "d", T0, {"preview": "p"})
    f = tmp_path / "g" / "Episode46.grants.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert s.parts("x") == {"preview": "p"}


# ---- the shared human gate ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("stdin,stdout,unattended,expect", [
    (True, True, None, True), (True, False, None, False), (False, True, None, False),
    (False, False, None, False), (True, True, "1", False), (True, True, "0", True)])
def test_is_human_needs_both_ends_on_a_terminal_and_no_unattended_flag(monkeypatch, stdin, stdout, unattended, expect):
    """Why: a captured stdout means a session may be reading what is shown; SIB_UNATTENDED=1 always wins."""
    from scripts.podcast_lib import human_gate
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: stdin)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: stdout)
    if unattended is None:
        monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    else:
        monkeypatch.setenv("SIB_UNATTENDED", unattended)
    assert human_gate.is_human() is expect


# ---- round 4: first-real-run blockers ------------------------------------------------------------------------------------------

SPOTIFY_OUT = ('$ python3 spotify_browser.py --upload 46\n{\n  "status": "success",\n  "episode_url": '
               '"https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk",\n  "title": "x"\n}\n')


def test_the_spotify_link_the_child_prints_is_recorded_so_the_announcement_is_not_stuck(io):
    """Why (N1): nothing else writes episode.links.spotify, so the Spotify step must record it itself."""
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    io.alive.clear()
    io.log_dir.mkdir(parents=True, exist_ok=True)
    (io.log_dir / "spotify_publish.log").write_text(SPOTIFY_OUT)
    io.finish("spotify_publish", 0)
    io.clock.tick(200)
    advance(state, STEPS, io.ctx, only=["spotify_publish"])
    assert state.status("spotify_publish") == "done"
    assert state.facts["spotify_url"].endswith("4rOoJ6Egrf8K2IrywzwOMk")
    meta = yaml.safe_load((io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text())
    assert meta["episode"]["links"]["spotify"] == state.facts["spotify_url"]


def test_a_spotify_link_already_in_the_yaml_is_not_overwritten(io):
    _mutate_yaml(io, lambda m: m["episode"]["links"].update(spotify="https://open.spotify.com/episode/KEEPKEEPKEEP1"))
    assert steps._record_spotify_link(io.ctx, _log(io, SPOTIFY_OUT)).endswith("4rOoJ6Egrf8K2IrywzwOMk")
    meta = yaml.safe_load((io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text())
    assert meta["episode"]["links"]["spotify"].endswith("KEEPKEEPKEEP1")


def _log(io, text):
    io.log_dir.mkdir(parents=True, exist_ok=True)
    f = io.log_dir / "x.log"
    f.write_text(text)
    return f


def test_a_log_without_a_spotify_url_records_nothing(io):
    assert steps._record_spotify_link(io.ctx, _log(io, '{"status": "uncertain", "episode_url": null}')) is None


# ---- N2: the children get the files that were hashed ------------------------------------------------------------------

def test_the_children_are_given_the_video_and_images_that_the_digest_covers(io):
    state = new_state(io, done=("thumbnails",), publish_at="2031-01-01T10:00",
                      youtube_visibility="public", youtube_publish_at="now")
    video = state.facts["master_video"]
    img = "design/generated/Episode46"
    yt = steps.youtube_publish(io.ctx, state, False).message
    sp = steps.spotify_publish(io.ctx, state, False).message
    assert f"--video={video}" in yt and f"{img}/d2/thumbnail-youtube-1920x1080-blue.png" in yt
    assert f"--video={video}" in sp and f"{img}/d2/podcast-cover-3000x3000-blue.png" in sp
    assert f"--thumbnail={io.repo}/{img}/d2/thumbnail-youtube-1920x1080-blue.png" in sp


@pytest.mark.parametrize("gone,step,words", [
    ("master_video", "youtube_publish", "master video is not recorded"),
    ("master_video", "spotify_publish", "master video is not recorded"),
    ("thumb", "youtube_publish", "thumbnail is missing"),
    ("cover", "spotify_publish", "cover is missing"),
    ("thumb", "spotify_publish", "thumbnail is missing"),
])
def test_a_go_cannot_be_approved_while_the_video_or_an_image_is_missing(io, gone, step, words):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    facts = {"youtube_visibility": "public", "youtube_publish_at": "now"} if step == "youtube_publish" else {}
    state = new_state(io, done=("thumbnails",), **facts)
    if gone == "master_video":
        del state.facts["master_video"]
    elif gone == "thumb":
        (io.repo / "design/generated/Episode46/d2/thumbnail-youtube-1920x1080-blue.png").unlink()
    else:
        (io.repo / "design/generated/Episode46/d2/podcast-cover-3000x3000-blue.png").unlink()
    with pytest.raises(NotReadyToApprove, match=words):
        digest(io, state, step)
    res = grant_steps(state, STEPS, io.ctx, [step])
    assert res.granted == [] and "cannot approve yet" in res.problems[step]


def test_the_deploy_cannot_be_approved_while_the_episode_page_would_still_change(io):
    from scripts.podcast_lib.release.advance import NotReadyToApprove
    state = deploy_state(io)
    del state.facts["youtube_id"]
    with pytest.raises(NotReadyToApprove, match="video id"):
        steps.site_deploy(io.ctx, state, False)
    state.facts["youtube_id"] = "FULL46_abcd"
    (io.repo / "hugosite/content/episode/episode46.md").write_text('+++\nyoutube = ""\n+++\n')
    with pytest.raises(NotReadyToApprove, match="empty youtube id"):
        steps.site_deploy(io.ctx, state, False)


def test_a_go_cannot_be_granted_before_the_steps_it_waits_on_are_done(io):
    state = new_state(io)                                   # thumbnails not done
    res = grant_steps(state, STEPS, io.ctx, ["youtube_publish"])
    assert res.granted == [] and "thumbnails" in res.problems["youtube_publish"]


def test_the_engine_shows_why_there_is_nothing_to_approve_instead_of_failing_the_step(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    del state.facts["master_video"]
    r = advance(state, STEPS, io.ctx, only=["youtube_publish"], missing=lambda s: [])
    assert r.steps[0]["status"] == "blocked_on_user" and "master video is not recorded" in r.steps[0]["message"]


# ---- N4 -----------------------------------------------------------------------------------------------------------------

def test_grant_steps_refuses_a_grant_when_the_digest_is_not_the_one_the_person_approved(io):
    """Why: advance --go must bind like `answer` does; what is hashed now must equal what was shown."""
    state = spotify_state(io)
    right = digest(io, state, "spotify_publish")
    assert grant_steps(state, STEPS, io.ctx, ["spotify_publish"], expect={"spotify_publish": "0" * 64}
                       ).problems["spotify_publish"].startswith("what you approved has changed")
    assert not state.grants.has("spotify_publish")
    assert grant_steps(state, STEPS, io.ctx, ["spotify_publish"], expect={"spotify_publish": right}
                       ).granted == ["spotify_publish"]


# ---- N5: the 2FA wake ---------------------------------------------------------------------------------------------------

def test_a_2fa_code_and_a_go_together_are_polled_every_5_minutes(tmp_path):
    table = [Step("p", "g", lambda c, s, go: Outcome("blocked_on_user", "x") if not go else Outcome("done"),
                  external=True)]
    io = FakeIO(tmp_path)
    state = ReleaseState.new(tmp_path / "s.json", 46, ["p"], T0, grants_dir=io.ctx.grants_dir)
    r = advance(state, table, io.ctx, missing=lambda step: ["spotify_2fa_code"])
    assert r.needs_user == ["go_p", "spotify_2fa_code"] and r.wake_in == 300


# ---- N7 / previews ------------------------------------------------------------------------------------------------------------

def test_the_deploy_preview_prints_the_amplify_target_and_each_file_with_size_and_hash(io, monkeypatch):
    state = deploy_state(io)
    io.run_results["git status"] = RunResult(0, "?? hugosite/content/episode/episode46.md\n", "")
    monkeypatch.setenv("SIB_AMPLIFY_PROFILE", "my-profile")
    msg = steps.site_deploy(io.ctx, state, False).message
    page = io.repo / "hugosite/content/episode/episode46.md"
    assert f"episode46.md | {page.stat().st_size} B | " in msg
    assert f"Amplify app {amplify.APP_ID} region {amplify.REGION} profile my-profile branch {amplify.BRANCH}" in msg


def test_the_youtube_preview_shows_title_description_start_and_chapter_count(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="now")
    _mutate_yaml(io, lambda m: (m["episode"].__setitem__("long_description", "word " * 100),
                                m.__setitem__("chapters", [{"t": "0:00"}, {"t": "1:00"}, {"t": "2:00"}])))
    msg = steps.youtube_publish(io.ctx, state, False).message
    assert "Episode 46 | Jenny White" in msg and "3 chapter(s)" in msg
    assert repr("word " * 40) in msg and "word " * 41 not in msg


# ---- N8: retro drift between retros -------------------------------------------------------------------------------------------

def test_a_ledger_remembers_the_tree_it_was_closed_on(tmp_path):
    led = RetroLedger(tmp_path / "g", 46)
    assert led.closed_tree() is None
    led.append(1, "sha", T0)
    led.close("abc")
    assert led.closed_tree() == "abc" and led.load()["open"] is False


def test_the_relevant_digest_ignores_files_a_retro_does_not_care_about():
    a = {"files": {"steps.py": "1", ".claude/skills/sib-clips/SKILL.md": "x"}}
    b = {"files": {"steps.py": "2", ".claude/skills/sib-clips/SKILL.md": "x"}}
    c = {"files": {"steps.py": "1", ".claude/skills/sib-clips/SKILL.md": "y"}}
    assert retro.relevant_digest(a) == retro.relevant_digest(b) != retro.relevant_digest(c)


# ---- lows ----------------------------------------------------------------------------------------------------------------------------

def test_a_state_file_that_is_not_json_is_a_clean_state_error(tmp_path):
    from scripts.podcast_lib.release.state import StateError
    f = tmp_path / "SIB_E46_release_state.json"
    for body in ("{truncated", "[1]", ""):
        f.write_text(body)
        with pytest.raises(StateError, match="cannot be read|not a release state"):
            ReleaseState.load(f)


def test_reading_a_private_dir_never_changes_its_mode(tmp_path):
    from scripts.podcast_lib.release.private import PrivateFileError, private_dir
    d = tmp_path / "d"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    with pytest.raises(PrivateFileError, match="0700"):
        private_dir(d, create=False)
    assert stat.S_IMODE(d.stat().st_mode) == 0o755
    private_dir(d)                                              # the writer may fix it
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_go_all_says_nothing_about_steps_that_are_already_done(io):
    state = spotify_state(io)
    advance(state, STEPS, io.ctx, only=["spotify_publish"], go=["spotify_publish"])
    res = grant_steps(state, STEPS, io.ctx, ["all"])
    assert "spotify_publish" not in res.problems


@pytest.mark.parametrize("change", ["youtube_block", "show_text"])
def test_a_spotify_go_is_bound_to_everything_its_description_is_rendered_from(io, monkeypatch, change):
    """Why: Spotify now sends the YouTube description, so editing the youtube: block or the show-wide template after
    the yes must void that yes."""
    from scripts.podcast_lib import episode_schema
    state = new_state(io, done=("thumbnails",), publish_at="2031-01-01T10:00")
    before = digest(io, state, "spotify_publish")
    if change == "youtube_block":
        _mutate_yaml(io, lambda m: m.setdefault("youtube", {}).update(guest_bio="A different bio."))
    else:
        d = episode_schema.load_defaults()
        d["youtube_description"]["boilerplate_intro"] += " Changed."
        monkeypatch.setattr(episode_schema, "load_defaults", lambda *a, **k: d)
    assert digest(io, state, "spotify_publish") != before
