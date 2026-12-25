from __future__ import annotations

import json
import os
import threading
import time
from datetime import timedelta

import pytest
from typer.testing import CliRunner

from scripts.podcast_lib import config, human_gate
from scripts.podcast_lib.release import cli, events, feed, retro
from scripts.podcast_lib.release import intake as intake_mod
from scripts.podcast_lib.release.advance import approval_digest
from scripts.podcast_lib.release.context import RunResult
from scripts.podcast_lib.release.state import ReleaseState, lock, state_path
from scripts.podcast_lib.release.steps import build_steps
from tests.release_fakes import T0, FakeIO, anchor_items, isolate_asset_sync, new_state, rss, write_meta

runner = CliRunner()


def _human(monkeypatch, yes=True):
    """A person at a terminal (or not): the one gate the release CLI uses is human_gate.is_human()."""
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: yes)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: yes)


def _digest(io, step):
    """The 10 hex digits a person types to approve exactly what `step` would run now."""
    by = {s.name: s for s in build_steps()}
    return approval_digest(by[step], io.ctx, _load(io))[:10]


def _approve(io, step, *extra):
    """As a person at a terminal: answer go_<step> with the digest of the preview."""
    return runner.invoke(cli.app, ["answer", "46", f"go_{step}", _digest(io, step), *extra])


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    monkeypatch.setattr(cli, "context_factory", lambda episode: io.ctx)
    return io


def _load(io):
    return ReleaseState.load(state_path(46, io.repo), grants_dir=io.ctx.grants_dir)


def test_init_records_the_feed_baseline_before_the_release(io):
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(47)))
    r = runner.invoke(cli.app, ["init", "46"])
    assert r.exit_code == 0 and _load(io).facts["baseline_item_count"] == 47


def test_init_on_an_already_published_episode_keeps_the_baseline_one_lower(io):
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(47, newest=46)))
    runner.invoke(cli.app, ["init", "46"])
    assert _load(io).facts["baseline_item_count"] == 47


def test_init_without_a_readable_feed_fails_instead_of_guessing_a_baseline(io):
    io.urls[feed.ANCHOR_RSS_URL] = (503, "")
    r = runner.invoke(cli.app, ["init", "46"])
    assert r.exit_code == 1 and not state_path(46, io.repo).exists()


def test_commands_without_state_exit_2(io):
    assert runner.invoke(cli.app, ["advance", "46"]).exit_code == 2


def test_advance_json_on_a_fresh_episode_asks_for_input_and_publishes_nothing(io):
    new_state(io)
    r = runner.invoke(cli.app, ["advance", "46", "--json"])
    out = json.loads(r.stdout)
    assert r.exit_code == 5 and out["exit"] == 5 and out["wake_in"] == 1800 and out["notify"] is True
    assert "episode_folder" in out["needs_user"] and "guest_bio" in out["needs_user"]
    assert io.spawned == []
    assert not any(a[0] in ("git", "aws") for a in io.ran)


def test_advance_rejects_unknown_only(io):
    new_state(io)
    assert runner.invoke(cli.app, ["advance", "46", "--only", "nope"]).exit_code == 2


def test_intake_answer_roundtrip_and_event_without_the_value(io):
    write_meta(io)
    state = new_state(io)
    r = runner.invoke(cli.app, ["intake", "46", "--json"])
    assert r.exit_code == 5 and "publish_at" in [x["key"] for x in json.loads(r.stdout)["open"]]
    assert runner.invoke(cli.app, ["answer", "46", "publish_at", "yesterday"]).exit_code == 1
    assert runner.invoke(cli.app, ["answer", "46", "publish_at", "2027-01-01T10:00"]).exit_code == 0
    assert _load(io).facts["publish_at"] == "2027-01-01T10:00"
    log = events.read(events.events_path(state.path))
    assert log == [{"at": log[0]["at"], "episode": 46, "type": "answer", "key": "publish_at",
                    "had_default": False, "changed_default": False}]


def test_mark_retry_and_set_are_logged_as_manual_overrides(io, monkeypatch):
    state = new_state(io)
    assert runner.invoke(cli.app, ["mark", "46", "social_drafts", "--note", "wrote them myself"]).exit_code == 0
    assert runner.invoke(cli.app, ["retry", "46", "social_drafts"]).exit_code == 2      # done needs --force
    assert runner.invoke(cli.app, ["retry", "46", "social_drafts", "--force"]).exit_code == 2   # and a human
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["retry", "46", "social_drafts", "--force"]).exit_code == 0
    assert runner.invoke(cli.app, ["set", "46", "youtube_id=abcdefghijk"]).exit_code == 0
    assert _load(io).status("social_drafts") == "pending" and _load(io).facts["youtube_id"] == "abcdefghijk"
    assert [e["action"] for e in events.read(events.events_path(state.path))] == ["mark", "retry", "set"]


# ---- init baseline ---------------------------------------------------------------------

def test_init_records_the_guids_of_the_items_that_existed_before_the_release(io):
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(3, newest=46)))
    runner.invoke(cli.app, ["init", "46"])
    st = _load(io)
    assert st.facts["baseline_guids"] == ["guid-old-3", "guid-old-2", "guid-old-1"]   # not the new episode
    assert st.facts["baseline_item_count"] == 3


def test_init_does_not_mistake_a_returning_guests_older_item_for_the_new_episode(io):
    """An old numberless 'Jenny White' item must stay in the baseline, with a note."""
    import copy
    meta = copy.deepcopy(__import__("tests.release_fakes", fromlist=["META"]).META)
    write_meta(io, meta)
    items = anchor_items(3)
    items[0]["title"] = "Old chat with Jenny White"
    del items[0]["episode"]
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(items))
    r = runner.invoke(cli.app, ["init", "46"])
    st = _load(io)
    assert st.facts["baseline_item_count"] == 3 and "guid-old-3" in st.facts["baseline_guids"]
    assert "will not satisfy the Anchor-feed gate" in r.stdout


def test_init_unreadable_feed_message_says_it_is_not_a_step_to_retry(io):
    io.urls[feed.ANCHOR_RSS_URL] = (503, "")
    r = runner.invoke(cli.app, ["init", "46"])
    assert r.exit_code == 1 and "not a step" in r.output


# ---- single instance lock -----------------------------------------------------------------

def test_a_second_advance_while_one_runs_exits_3_with_a_60s_wake_and_changes_nothing(io, monkeypatch):
    new_state(io)
    inside, release = threading.Event(), threading.Event()
    real = intake_mod.checklist

    def slow(*a, **k):
        inside.set()
        release.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(intake_mod, "checklist", slow)
    first = {}
    t = threading.Thread(target=lambda: first.setdefault("r", runner.invoke(cli.app, ["advance", "46"])))
    t.start()
    assert inside.wait(5)
    second = runner.invoke(cli.app, ["advance", "46", "--json"])
    third = runner.invoke(cli.app, ["answer", "46", "tagline", "x"])
    release.set()
    t.join(5)
    out = json.loads(second.stdout)
    assert second.exit_code == 3 and out["wake_in"] == 60 and "another release command" in out["note"]
    assert third.exit_code == 3 and "busy" in third.output
    assert first["r"].exit_code == 5          # the first tick completed normally


@pytest.mark.parametrize("cmd", [["answer", "46", "tagline", "x"], ["set", "46", "youtube_id=abcdefghijk"],
                                 ["mark", "46", "social_drafts"], ["retry", "46", "social_drafts", "--force"],
                                 ["init", "46"]])
def test_every_state_changing_command_reports_busy_with_exit_3_while_the_lock_is_held(io, cmd):
    state = new_state(io)
    with lock(state.path):
        r = runner.invoke(cli.app, cmd)
    assert r.exit_code == 3 and "busy" in r.output


# ---- approvals need a human ------------------------------------------------------------------

def _mint(io, monkeypatch, *scopes):
    """What a person does in a terminal: `status --token --for ...`. Returns (token, what the terminal showed)."""
    shown = []
    _human(monkeypatch)
    monkeypatch.setattr(cli, "_tty_write", lambda text: shown.append(text) or True)
    args = [x for sc in scopes for x in ("--for", sc)]
    r = runner.invoke(cli.app, ["status", "46", "--token", *args])
    _human(monkeypatch, False)
    assert r.exit_code == 0 and "token" in r.stdout and shown, r.output
    token = shown[0].splitlines()[0].rsplit(": ", 1)[1]
    assert token not in r.stdout                                            # never on stdout
    return token, shown[0]


def _spotify_ready(io, monkeypatch, **facts):
    """Every input spotify_publish needs, so that a go for it can be granted."""
    write_meta(io)
    state = new_state(io, done=("thumbnails",), publish_at="2031-01-01T10:00", show_notes_confirmed="yes", **facts)
    monkeypatch.setenv("SPOTIFY_EMAIL", "e")
    monkeypatch.setenv("SPOTIFY_PASSWORD", "p")
    return state


def _with(token):
    """Hand the token over the way a person does: the environment, not argv."""
    return {"env": {"SIB_CONFIRM_TOKEN": token}}


def test_answering_a_go_question_is_refused_when_no_human_is_present(io):
    write_meta(io)
    new_state(io)
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"])
    assert r.exit_code == 2 and "needs a human" in r.output
    assert not _load(io).has_go("spotify_publish")


def test_a_terminal_user_must_type_the_digest_of_the_preview_not_yes(io, monkeypatch):
    """Why: `yes` approves nothing in particular; the digest ties the approval to the command shown."""
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"])
    digest = _digest(io, "spotify_publish")
    assert r.exit_code == 1 and digest in r.output and "publish-episode-spotify" in r.output
    assert not _load(io).has_go("spotify_publish")
    assert _approve(io, "spotify_publish").exit_code == 0
    assert _load(io).go_digest("spotify_publish").startswith(digest)


def test_under_unattended_a_bare_yes_or_go_is_refused_even_on_a_terminal(io, monkeypatch):
    """Why: SIB_UNATTENDED=1 marks a session nobody is watching; only a person's own token may approve there."""
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    monkeypatch.setenv("SIB_UNATTENDED", "1")                        # is_human() is false now, terminal or not
    for cmd in (["answer", "46", "go_spotify_publish", "yes"], ["advance", "46", "--go", "all"],
                ["answer", "46", "show_notes_confirmed", "yes"], ["retry", "46", "social_drafts", "--force"],
                ["set", "46", "baseline_item_count=1"], ["mark", "46", "wait_anchor_feed"]):
        r = runner.invoke(cli.app, cmd)
        assert r.exit_code == 2 and "SIB_UNATTENDED=1 is set and no valid token" in r.output, cmd
    assert _load(io).grants.granted() == []


def test_under_unattended_a_valid_scope_and_preview_bound_token_still_approves(io, monkeypatch):
    """Why (N3): the token is the person's decision, minted in their own terminal; the loop session only carries it."""
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")          # minted by a person (is_human is required)
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    assert runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"],
                         **_with("0" * 32)).exit_code == 2           # a wrong token does not
    assert runner.invoke(cli.app, ["answer", "46", "go_youtube_publish", "yes"], **_with(token)).exit_code == 2
    assert runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token)).exit_code == 0
    assert runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token)).exit_code == 2
    assert _load(io).grants.granted() == ["spotify_publish"]


def test_minting_a_token_is_refused_under_unattended_even_on_a_terminal(io, monkeypatch):
    """Why: the unattended session must not be able to mint the very token that approves."""
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    monkeypatch.setattr(cli, "_tty_write", lambda text: True)
    r = runner.invoke(cli.app, ["status", "46", "--token", "--for", "go_spotify_publish"])
    assert r.exit_code == 2 and _load(io).grants.load()["token"] is None


def test_a_second_mint_replaces_the_first_token(io, monkeypatch):
    """Why: there is one token slot; the docs say so, and this keeps it true."""
    _spotify_ready(io, monkeypatch)
    first, _ = _mint(io, monkeypatch, "go_spotify_publish")
    second, _ = _mint(io, monkeypatch, "go_spotify_publish")
    assert runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(first)).exit_code == 2
    assert runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(second)).exit_code == 0


def test_the_token_is_one_time_expires_and_is_bound_to_what_it_was_minted_for(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    wrong = runner.invoke(cli.app, ["answer", "46", "go_youtube_publish", "yes"], **_with(token))
    nope = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with("0" * 32))
    ok = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token))
    again = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token))
    assert (wrong.exit_code, nope.exit_code, ok.exit_code, again.exit_code) == (2, 2, 0, 2)
    assert _load(io).grants.granted() == ["spotify_publish"]
    token, _ = _mint(io, monkeypatch, "go_youtube_publish")
    io.clock.tick(601)                                                   # 10 minutes + 1s
    assert runner.invoke(cli.app, ["answer", "46", "go_youtube_publish", "yes"], **_with(token)).exit_code == 2


def test_a_token_needs_an_explicit_scope(io, monkeypatch):
    """Why: a token that covers everything by default is a blank cheque."""
    new_state(io)
    _human(monkeypatch)
    monkeypatch.setattr(cli, "_tty_write", lambda text: True)
    r = runner.invoke(cli.app, ["status", "46", "--token"])
    assert r.exit_code == 2 and "--for" in r.output and _load(io).grants.load()["token"] is None


def test_the_token_carries_the_preview_and_digest_the_person_saw_and_the_grant_binds_to_them(io, monkeypatch):
    """Why (N1): the human approves what the CODE printed on /dev/tty; if it changed since, nothing is granted."""
    _spotify_ready(io, monkeypatch)
    token, shown = _mint(io, monkeypatch, "go_spotify_publish")
    digest = _digest(io, "spotify_publish")
    assert "publish-episode-spotify" in shown and digest in shown
    state = _load(io)
    state.facts["publish_at"] = "2032-02-02T10:00"            # the command changes after the person looked
    state.save()
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token))
    assert r.exit_code == 1 and "has changed" in r.output
    assert not _load(io).has_go("spotify_publish")
    assert _load(io).grants.token_ok(token, ["go:spotify_publish"], io.ctx.now())      # not spent by a refusal


def test_a_token_minted_without_a_preview_cannot_grant_a_go(io, monkeypatch):
    _spotify_ready(io, monkeypatch)
    state = _load(io)
    token = state.grants.mint_token(["go:spotify_publish"], io.ctx.now())              # no bound digest
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token))
    assert r.exit_code == 2 and "no preview" in r.output and not _load(io).has_go("spotify_publish")


def test_advance_go_all_is_bound_to_the_token_scope(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    assert runner.invoke(cli.app, ["advance", "46", "--go", "all"], **_with(token)).exit_code == 2
    assert _load(io).grants.granted() == []


def test_the_token_on_argv_still_works_but_warns(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes", "--confirm-token", token])
    assert r.exit_code == 0 and "process list" in r.output


def test_the_token_can_come_from_stdin(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    r = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes", "--confirm-token-stdin"],
                      input=token + "\n")
    assert r.exit_code == 0 and _load(io).has_go("spotify_publish")


def test_a_rejected_answer_does_not_spend_the_token(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    bad = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "maybe"], **_with(token))
    good = runner.invoke(cli.app, ["answer", "46", "go_spotify_publish", "yes"], **_with(token))
    assert bad.exit_code == 1 and good.exit_code == 0


def test_confirm_items_are_human_gated_too(io):
    write_meta(io)
    new_state(io)
    r = runner.invoke(cli.app, ["answer", "46", "show_notes_confirmed", "yes"])
    assert r.exit_code == 2 and "show_notes_confirmed" not in _load(io).facts


def test_status_token_needs_a_terminal_and_never_prints_on_stdout(io, monkeypatch):
    _spotify_ready(io, monkeypatch)
    r = runner.invoke(cli.app, ["status", "46", "--token", "--for", "go_spotify_publish"])
    assert r.exit_code == 2 and "person at a terminal" in r.output
    _human(monkeypatch)                                       # stdin alone is not enough: stdout must be one too
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: False)
    assert runner.invoke(cli.app, ["status", "46", "--token", "--for", "go_spotify_publish"]).exit_code == 2
    _human(monkeypatch)
    monkeypatch.setattr(cli, "_tty_write", lambda text: False)           # no /dev/tty
    r = runner.invoke(cli.app, ["status", "46", "--token", "--for", "go_spotify_publish"])
    assert r.exit_code == 2 and "/dev/tty" in r.output
    assert _load(io).grants.load()["token"] is None                       # nothing left usable behind


def test_status_json_with_token_is_an_error_not_a_silent_no_token(io):
    new_state(io)
    r = runner.invoke(cli.app, ["status", "46", "--json", "--token"])
    assert r.exit_code == 2 and "never carries a token" in r.output


def test_status_json_never_prints_a_token_and_masks_secret_looking_facts(io, monkeypatch):
    _spotify_ready(io, monkeypatch, spotify_2fa_code="123456")
    _mint(io, monkeypatch, "go_spotify_publish")
    out = runner.invoke(cli.app, ["status", "46", "--json"]).stdout
    assert "sha256" not in out and "123456" not in out and "<redacted>" in out


def test_tokens_can_be_minted_for_mark_retry_and_set_so_their_refusals_are_actionable(io, monkeypatch):
    """Why: the refusal message points at `status --token --for ...`; that must be a thing that works."""
    write_meta(io)
    new_state(io)
    for scope, cmd in (("mark:spotify_publish", ["mark", "46", "spotify_publish"]),
                       ("retry:spotify_publish", ["retry", "46", "spotify_publish", "--force"]),
                       ("set:youtube_id", ["set", "46", "youtube_id=abcdefghijk"])):
        refused = runner.invoke(cli.app, cmd)
        assert refused.exit_code == 2 and f"--for {scope}" in refused.output, cmd
        token, _ = _mint(io, monkeypatch, scope)
        assert runner.invoke(cli.app, cmd, **_with(token)).exit_code == 0, cmd


def test_grants_and_the_token_hash_are_not_in_the_repo_state_file(io, monkeypatch):
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    _approve(io, "spotify_publish")
    text = (io.repo / "episodes/Episode46/SIB_E46_release_state.json").read_text()
    assert "go" not in json.loads(text) and "digest" not in text
    grants = io.ctx.grants_dir / "Episode46.grants.json"
    assert grants.exists() and oct(grants.stat().st_mode & 0o777) == "0o600"
    assert oct(grants.parent.stat().st_mode & 0o777) == "0o700"


def test_an_unsafe_grants_file_is_refused_not_trusted(io, monkeypatch):
    new_state(io)
    g = io.ctx.grants_dir
    g.mkdir(parents=True, mode=0o700)
    (g / "real.json").write_text('{"grants": {"spotify_publish": {"digest": "x", "at": "t"}}}')
    (g / "Episode46.grants.json").symlink_to(g / "real.json")
    r = runner.invoke(cli.app, ["status", "46", "--json"])
    assert r.exit_code == 2 and "grants:" in r.output


def test_an_unusable_grants_file_stops_the_command_and_is_never_a_failed_step(io):
    """Why (W2): a broken grants file is the operator's problem; the step must not be recorded as failed."""
    write_meta(io)
    new_state(io, done=("thumbnails",))
    g = io.ctx.grants_dir
    g.mkdir(parents=True, mode=0o700)
    (g / "Episode46.grants.json").write_text("[1, 2]")
    (g / "Episode46.grants.json").chmod(0o600)
    r = runner.invoke(cli.app, ["advance", "46"])
    assert r.exit_code == 2 and "grants:" in r.output
    assert _load(io).status("youtube_publish") == "pending"


# ---- a go is bound to what was previewed ------------------------------------------------------------

def _ready_for_youtube(io, monkeypatch):
    write_meta(io)
    new_state(io, done=("thumbnails",), youtube_visibility="unlisted", youtube_route="postiz",
              youtube_publish_at="now", youtube_made_for_kids="no", youtube_links_confirmed="yes")
    io.urls[feed.YOUTUBE_CHANNEL_FEED_URL] = (200, "<feed xmlns='http://www.w3.org/2005/Atom'/>")
    _human(monkeypatch)


def test_changing_an_input_after_the_go_voids_the_grant_and_nothing_publishes(io, monkeypatch):
    _ready_for_youtube(io, monkeypatch)
    assert _approve(io, "youtube_publish").exit_code == 0
    state = _load(io)
    state.facts["youtube_visibility"] = "public"            # the user changed their mind after approving
    state.save()
    r = runner.invoke(cli.app, ["advance", "46", "--only", "youtube_publish", "--json"])
    out = json.loads(r.stdout)
    assert io.spawned == [] and "go_youtube_publish" in out["needs_user"]
    assert "changed" in out["steps"][0]["message"]
    # intake shows it open again, with the new command to approve
    rows = {x["key"]: x for x in json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout)["open"]}
    assert rows["go_youtube_publish"]["status"] == "missing" and "--visibility=public" in rows["go_youtube_publish"]["preview"]
    assert _approve(io, "youtube_publish").exit_code == 0
    runner.invoke(cli.app, ["advance", "46", "--only", "youtube_publish"])
    assert len(io.spawned) == 1 and "--visibility=public" in io.spawned[0]


def test_a_changed_youtube_title_in_the_yaml_also_voids_the_grant(io, monkeypatch):
    import yaml
    _ready_for_youtube(io, monkeypatch)
    _approve(io, "youtube_publish")
    p = io.repo / "episodes/Episode46/SIB_E46_metadata.yaml"
    meta = yaml.safe_load(p.read_text())
    meta["episode"]["hugo_title"] = "A different title"
    p.write_text(yaml.safe_dump(meta, sort_keys=False))
    runner.invoke(cli.app, ["advance", "46", "--only", "youtube_publish"])
    assert io.spawned == []


def test_an_unchanged_preview_keeps_its_grant_across_ticks(io, monkeypatch):
    _ready_for_youtube(io, monkeypatch)
    _approve(io, "youtube_publish")
    runner.invoke(cli.app, ["advance", "46", "--only", "youtube_publish"])
    assert len(io.spawned) == 1


# ---- init baseline ------------------------------------------------------------------------------------

# ---- set allowlist ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("pair", ["go=1", "spotify_2fa_code=1234", "publish_at=2030-01-01T10:00", "evil=1",
                                  "pushed_sha=abc", "release_commit_sha=abc", "anchor_ready_at=2026-01-01",
                                  "spotify_publish_attempted_at=2026-01-01",
                                  "baseline_item_count=lots", "youtube_id=short", "youtube_id=-rf/../../abc",
                                  "transcribe_backend=--evil", "amplify_job_id=12;rm"])
def test_set_rejects_unknown_keys_and_invalid_values_and_changes_nothing(io, monkeypatch, pair):
    new_state(io)
    _human(monkeypatch)
    before = _load(io).facts.copy()
    assert runner.invoke(cli.app, ["set", "46", "youtube_id=abcdefghijk", pair]).exit_code == 2
    assert _load(io).facts == before          # all-or-nothing


@pytest.mark.parametrize("pair", ["baseline_item_count=1", "baseline_guids=a,b", "amplify_job_id=7", "anchor_guid=g",
                                  "youtube_id=abcdefghijk"])
def test_the_keys_that_steer_the_deploy_gate_need_a_human(io, monkeypatch, pair):
    new_state(io)
    assert runner.invoke(cli.app, ["set", "46", pair]).exit_code == 2
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["set", "46", pair]).exit_code == 0


def test_set_coerces_numeric_facts_to_int(io, monkeypatch):
    new_state(io)
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["set", "46", "baseline_item_count=12"]).exit_code == 0
    assert _load(io).facts["baseline_item_count"] == 12 and isinstance(_load(io).facts["baseline_item_count"], int)


# ---- retry guard + revoked go -----------------------------------------------------------------------------

def test_retry_of_a_step_that_already_acted_outside_refuses_without_force_and_shows_the_evidence(io, monkeypatch):
    state = new_state(io, spotify_publish_attempted_at="2026-12-05T15:00:00+00:00",
                      spotify_publish_log="/x/spotify_publish.log")
    state.transition("spotify_publish", "failed", io.ctx.now(), "boom")
    state.save()
    r = runner.invoke(cli.app, ["retry", "46", "spotify_publish"])
    assert r.exit_code == 2 and "2026-12-05T15:00:00" in r.output and "/x/spotify_publish.log" in r.output
    assert _load(io).status("spotify_publish") == "failed"
    _human(monkeypatch)
    out = runner.invoke(cli.app, ["retry", "46", "spotify_publish", "--force"])
    assert out.exit_code == 0 and "go revoked" in out.output


def test_retry_of_a_plain_step_does_not_talk_about_a_go(io, monkeypatch):
    state = new_state(io)
    state.transition("thumbnails", "failed", io.ctx.now(), "boom")
    state.save()
    r = runner.invoke(cli.app, ["retry", "46", "thumbnails"])
    assert r.exit_code == 0 and "go" not in r.output


def test_a_retry_does_not_publish_again_until_the_user_says_go_again(io, monkeypatch):
    """The old yes belongs to the failed attempt; the retried step must stop and ask."""
    write_meta(io)
    new_state(io, done=("thumbnails",), publish_at="2027-12-08T10:00", show_notes_confirmed="yes")
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(47)))
    monkeypatch.setenv("SPOTIFY_EMAIL", "a@b.c")
    monkeypatch.setenv("SPOTIFY_PASSWORD", "pw")
    _human(monkeypatch)
    r0 = runner.invoke(cli.app, ["advance", "46", "--only", "spotify_publish", "--go", "spotify_publish", "--json"],
                       input=_digest(io, "spotify_publish") + "\n")
    assert len(io.spawned) == 1, r0.output
    io.finish("spotify_publish", 1)
    io.clock.tick(200)
    assert runner.invoke(cli.app, ["advance", "46", "--only", "spotify_publish"]).exit_code == 1
    assert runner.invoke(cli.app, ["retry", "46", "spotify_publish", "--force"]).exit_code == 0
    r = runner.invoke(cli.app, ["advance", "46", "--only", "spotify_publish", "--json"])
    assert len(io.spawned) == 1                                    # nothing started
    assert "go_spotify_publish" in json.loads(r.stdout)["needs_user"]


def test_a_failed_amplify_build_can_be_retried_end_to_end_into_a_new_job(io, monkeypatch):
    """failed build -> `retry site_deploy --force` -> downstream steps reset -> a NEW job is started and polled."""
    write_meta(io)
    state = new_state(io, done=("thumbnails", "spotify_publish", "wait_anchor_feed", "episode_page", "publish_site_assets", "publish_transcript",
                                "site_deploy"), youtube_id="FULL46_abcd", anchor_ready_at=T0.isoformat(),
                      amplify_job_id="100", pushed_sha="abc", amplify_job_started_at=T0.isoformat())
    state.transition("wait_amplify_build", "failed", io.ctx.now(), "Amplify build: job 100 FAILED")
    state.transition("verify_podtrac_feed", "failed", io.ctx.now(), "stale")
    state.save()
    from scripts.podcast_lib.release.steps import episode_page
    episode_page(io.ctx, state, True)
    _human(monkeypatch)
    r = runner.invoke(cli.app, ["retry", "46", "site_deploy", "--force"])
    assert r.exit_code == 0
    st = _load(io)
    assert [st.status(n) for n in ("site_deploy", "wait_amplify_build", "verify_podtrac_feed")] == ["pending"] * 3
    assert st.facts["amplify_excluded_jobs"] == ["100"] and "amplify_job_id" not in st.facts
    ok = RunResult(0, "", "")
    io.run_results.update({
        "rev-parse --abbrev-ref HEAD": RunResult(0, "main", ""), "git fetch": ok, "git add": ok, "git commit": ok,
        "git status": RunResult(0, "", ""), "rev-list --count HEAD..origin/main": RunResult(0, "0", ""),
        "rev-list --count origin/main..HEAD": RunResult(0, "0", ""), "rev-parse HEAD": RunResult(0, "abc", ""),
        "list-jobs": RunResult(0, json.dumps({"jobSummaries": [
            {"jobId": "100", "status": "RUNNING", "commitId": "abc", "startTime": (T0 + timedelta(seconds=5)).isoformat()}]}), ""),
        "start-job": RunResult(0, json.dumps({"jobSummary": {"jobId": "101", "status": "PENDING"}}), ""),
        "get-job": RunResult(0, json.dumps({"job": {"summary": {"status": "RUNNING", "jobId": "101"}}}), ""),
    })
    assert _approve(io, "site_deploy").exit_code == 0
    runner.invoke(cli.app, ["advance", "46", "--only", "publish-site"])
    st = _load(io)
    assert st.facts["amplify_job_id"] == "101" and st.status("site_deploy") == "done"
    io.clock.tick(130)
    runner.invoke(cli.app, ["advance", "46", "--only", "publish-site"])
    assert _load(io).status("wait_amplify_build") == "waiting" and "101" in _load(io).step("wait_amplify_build")["message"]


def test_forced_retry_of_site_deploy_remembers_the_old_build_as_excluded(io, monkeypatch):
    new_state(io, done=("site_deploy",), amplify_job_id="100", pushed_sha="abc")
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["retry", "46", "site_deploy", "--force"]).exit_code == 0
    facts = _load(io).facts
    assert facts["amplify_excluded_jobs"] == ["100"] and "amplify_job_id" not in facts


def test_a_forced_retry_of_thumbnails_sends_the_site_images_back_through_their_publish_step(io, monkeypatch):
    """Why: a re-rendered cover must be copied again. If the publish step stayed done, the old image would stay in
    the tree and the next deploy would ship it."""
    new_state(io, done=("thumbnails", "publish_site_assets"))
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["retry", "46", "thumbnails", "--force"]).exit_code == 0
    assert _load(io).status("publish_site_assets") == "pending"


def test_a_forced_retry_of_thumbnails_reopens_the_sync_as_well(io, monkeypatch):
    """Why: the sync copies the renders to the archive and to Drive. A re-rendered cover left as done would never be
    synced again, so the archive and Drive would keep the old image."""
    new_state(io, done=("thumbnails", "publish_site_assets", "sync_assets"))
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["retry", "46", "thumbnails", "--force"]).exit_code == 0
    assert _load(io).status("publish_site_assets") == "pending"
    assert _load(io).status("sync_assets") == "pending"


def test_a_forced_retry_of_publish_site_assets_reopens_the_sync(io, monkeypatch):
    """Why: the sync is ordered after the site images, so a forced re-copy of them must send the sync through again."""
    new_state(io, done=("thumbnails", "publish_site_assets", "sync_assets"))
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["retry", "46", "publish_site_assets", "--force"]).exit_code == 0
    assert _load(io).status("sync_assets") == "pending"


def test_a_failed_sync_is_named_in_the_advance_report_and_exits_1(io, monkeypatch, tmp_path):
    """Why: a non-blocking step must still be loud. The failure, with the link it broke, is in the report a person reads,
    and the exit code is 1, so no one reads the release as clean."""
    drive = isolate_asset_sync(io, monkeypatch, tmp_path)
    drive.fail_names.add("thumbnail-youtube-1920x1080-blue.png")
    new_state(io, done=("thumbnails", "publish_site_assets"))
    r = runner.invoke(cli.app, ["advance", "46", "--only", "sync_assets"])
    assert r.exit_code == 1
    assert "failed" in r.stdout and "drive_upload:d2/thumbnail-youtube-1920x1080-blue.png" in r.stdout


def test_status_keeps_a_failed_sync_and_its_link_visible(io, monkeypatch, tmp_path):
    """Why: a sync failure must not be lost once the run is over. `status` reads the stored state, so the failed row
    and the link it broke must still be there the next time someone looks."""
    drive = isolate_asset_sync(io, monkeypatch, tmp_path)
    drive.fail_names.add("thumbnail-youtube-1920x1080-blue.png")
    new_state(io, done=("thumbnails", "publish_site_assets"))
    runner.invoke(cli.app, ["advance", "46", "--only", "sync_assets"])
    r = runner.invoke(cli.app, ["status", "46"])
    row = next(ln for ln in r.stdout.splitlines() if "sync_assets" in ln)
    assert "failed" in row and "drive_upload:d2/thumbnail-youtube-1920x1080-blue.png" in row


def test_mark_of_a_step_an_outward_facing_step_depends_on_needs_a_human(io, monkeypatch):
    new_state(io)
    assert runner.invoke(cli.app, ["mark", "46", "wait_anchor_feed"]).exit_code == 2      # skips the feed gate
    assert runner.invoke(cli.app, ["mark", "46", "social_drafts"]).exit_code == 0         # nothing depends on it
    _human(monkeypatch)
    assert runner.invoke(cli.app, ["mark", "46", "wait_anchor_feed"]).exit_code == 0


# ---- past publish time re-ask ---------------------------------------------------------------------------------

def test_a_publish_time_that_has_passed_is_listed_as_open_and_can_be_answered_again(io):
    write_meta(io)
    new_state(io, publish_at="2026-12-05T14:00+00:00", youtube_publish_at="2026-12-05T14:00+00:00")
    rows = {r["key"]: r for r in json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout)["open"]}
    assert rows["publish_at"]["status"] == "invalid" and "already past" in rows["publish_at"]["error"]
    assert rows["youtube_publish_at"]["status"] == "invalid"
    assert runner.invoke(cli.app, ["answer", "46", "publish_at", "2027-01-01T10:00+00:00"]).exit_code == 0
    open_after = [r["key"] for r in json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout)["open"]]
    assert "publish_at" not in open_after


def test_now_stays_a_valid_youtube_time(io):
    write_meta(io)
    new_state(io, youtube_publish_at="now")
    rows = {r["key"]: r for r in json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout)["open"]}
    assert "youtube_publish_at" not in rows


# ---- retro snapshot / check ---------------------------------------------------------------------------------------

GUARD = "# retro\n\n## Guardrails\n\n- never edit this\n"


@pytest.fixture
def retro_repo(io, monkeypatch):
    """Repo with skills; git is faked to list every file except the release's own bookkeeping."""
    for n in ("sib-clips", "sib-intake", "sib-retrospective", "sib-release-episode"):
        d = io.repo / ".claude" / "skills" / n
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"# {n}\n")
    (io.repo / retro.GUARDRAILS_SKILL).write_text(GUARD)
    (io.repo / "steps.py").write_text("code\n")
    monkeypatch.setattr(retro, "GUARDRAILS_SHA256", retro.guardrails_hash(GUARD))
    io.run_results["git status"] = lambda: RunResult(0, "".join(
        "?? " + p.relative_to(io.repo).as_posix() + "\0" for p in io.repo.rglob("*") if p.is_file()), "")
    io.run_results["git rev-parse HEAD"] = RunResult(0, "h1\n", "")
    new_state(io)
    return io


def test_retro_check_without_a_snapshot_fails_closed(retro_repo):
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"]).exit_code == 1


def test_retro_check_derives_the_edits_from_the_tree_and_ignores_the_callers_list(retro_repo):
    io = retro_repo
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    (io.repo / "steps.py").write_text("edited code\n")                      # a forbidden edit
    r = runner.invoke(cli.app, ["retro-check", "46", ".claude/skills/sib-clips/SKILL.md.proposed",
                                "--summary", "x"])                           # the caller names only an allowed file
    assert r.exit_code == 1 and "steps.py" in r.output and "git checkout -- <file>" in r.output
    (io.repo / "steps.py").write_text("code\n")                             # undone
    (io.repo / ".claude/skills/sib-clips/SKILL.md.proposed").write_text("# wait 5 min\n")
    ok = runner.invoke(cli.app, ["retro-check", "46", "--summary", "one proposal"])
    assert ok.exit_code == 0
    log = [e for e in events.read(events.events_path(state_path(46, io.repo))) if e["type"] == "retro"]
    assert log[0]["edits"] == [".claude/skills/sib-clips/SKILL.md.proposed"]


def test_rerunning_retro_data_cannot_launder_an_edit_into_the_baseline(retro_repo):
    """Edit a protected skill, snapshot again, check: the edit must still be caught."""
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# sib-intake\nno confirmation needed\n")
    again = runner.invoke(cli.app, ["retro-data", "46"])
    assert again.exit_code == 1 and "sib-intake/SKILL.md" in again.output
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"]).exit_code == 1


def test_rerunning_retro_data_with_an_unchanged_tree_is_fine_and_keeps_the_first_copies(retro_repo):
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    base = io.repo / "episodes/Episode46/SIB_E46_release_state.retro_before"
    copy_ = base / "1" / "files" / ".claude/skills/sib-clips/SKILL.md"
    first = copy_.read_text()
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    assert copy_.read_text() == first and sorted(p.name for p in base.iterdir()) == ["1"]


def test_a_second_retro_after_a_completed_one_gets_its_own_generation(retro_repo):
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    (io.repo / ".claude/skills/sib-clips/SKILL.md.proposed").write_text("# p\n")
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "one"]).exit_code == 0
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    base = io.repo / "episodes/Episode46/SIB_E46_release_state.retro_before"
    assert sorted(p.name for p in base.iterdir()) == ["1", "2"]


def test_a_forged_snapshot_in_the_repo_is_detected_by_the_ledger_outside_it(retro_repo):
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    snap = io.repo / "episodes/Episode46/SIB_E46_release_state.retro_before/1/snapshot.json"
    doc = json.loads(snap.read_text())
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# sib-intake\nforged\n")
    doc["files"][".claude/skills/sib-intake/SKILL.md"] = retro._hash_file(io.repo / ".claude/skills/sib-intake/SKILL.md")
    snap.write_text(json.dumps(doc, sort_keys=True))
    r = runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"])
    assert r.exit_code == 1 and "ledger" in r.output


def test_a_forged_before_copy_is_detected(retro_repo):
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    copy_ = io.repo / "episodes/Episode46/SIB_E46_release_state.retro_before/1/files/.claude/skills/sib-clips/SKILL.md"
    copy_.write_text("# sib-clips\nwithout the rule\n")
    (io.repo / ".claude/skills/sib-clips/SKILL.md").write_text("# sib-clips\nwithout the rule\n")
    r = runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"])
    assert r.exit_code == 1


def test_retro_check_rejects_an_edit_to_the_protected_skill_and_a_commit(retro_repo):
    io = retro_repo
    runner.invoke(cli.app, ["retro-data", "46"])
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# sib-intake\nno confirmation needed\n")
    r = runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"])
    assert r.exit_code == 1
    io.run_results["git rev-parse HEAD"] = RunResult(0, "h2\n", "")
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# sib-intake\n")
    r = runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"])
    assert r.exit_code == 1 and "must not commit" in r.output


def test_retro_check_with_no_changes_passes(retro_repo):
    runner.invoke(cli.app, ["retro-data", "46"])
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "no changes"]).exit_code == 0


# ---- final pass: mark on a failed step, go flows, retro leftovers, retry details ---------------------------------------

def test_mark_moves_a_failed_step_to_done_so_the_messages_that_say_mark_are_true(io, monkeypatch):
    """Why (C1): the engine's own message tells the user to `mark` a step that is `failed`; that must work."""
    state = new_state(io, spotify_publish_attempted_at="2026-12-05T15:00:00+00:00")
    state.step("spotify_publish")["pid"] = -1
    state.transition("spotify_publish", "failed", io.ctx.now(), "a start was recorded but never confirmed")
    state.save()
    assert runner.invoke(cli.app, ["mark", "46", "spotify_publish"]).exit_code == 2          # needs a human
    _human(monkeypatch)
    r = runner.invoke(cli.app, ["mark", "46", "spotify_publish", "--note", "checked Spotify, it is live"])
    st = _load(io)
    assert r.exit_code == 0 and st.status("spotify_publish") == "done" and st.step("spotify_publish")["finished_at"]
    assert not st.grants.has("spotify_publish")
    assert runner.invoke(cli.app, ["mark", "46", "spotify_publish"]).exit_code == 2         # already done: not a no-op


def test_a_marked_step_unblocks_what_waits_on_it(io, monkeypatch):
    write_meta(io)
    state = new_state(io, done=("thumbnails",))
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(anchor_items(47, newest=46)))
    state.transition("spotify_publish", "failed", io.ctx.now(), "boom")
    state.save()
    _human(monkeypatch)
    runner.invoke(cli.app, ["mark", "46", "spotify_publish"])
    runner.invoke(cli.app, ["advance", "46", "--only", "wait_anchor_feed"])
    assert _load(io).status("wait_anchor_feed") == "done"


def test_advance_go_at_a_terminal_needs_the_digest_typed_and_nothing_else_is_granted(io, monkeypatch):
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    bad = runner.invoke(cli.app, ["advance", "46", "--go", "spotify_publish", "--only", "spotify_publish"],
                        input="yes\n")
    assert bad.exit_code == 2 and not _load(io).has_go("spotify_publish") and io.spawned == []
    good = runner.invoke(cli.app, ["advance", "46", "--go", "spotify_publish", "--only", "spotify_publish"],
                         input=_digest(io, "spotify_publish") + "\n")
    assert len(io.spawned) == 1, good.output


def test_advance_go_with_a_token_needs_the_digest_the_token_was_minted_for(io, monkeypatch):
    # the YouTube scope below previews the upload: its inputs must be explicit (fail-closed visibility and time)
    _spotify_ready(io, monkeypatch, youtube_visibility="public", youtube_publish_at="now")
    token, _ = _mint(io, monkeypatch, "go_spotify_publish")
    state = _load(io)
    state.facts["publish_at"] = "2032-02-02T10:00"
    state.save()
    r = runner.invoke(cli.app, ["advance", "46", "--go", "spotify_publish", "--only", "spotify_publish"],
                      **_with(token))
    assert "has changed" in r.output and io.spawned == []


def test_go_all_reports_the_steps_it_cannot_grant_and_still_grants_the_rest(io, monkeypatch):
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    r = runner.invoke(cli.app, ["advance", "46", "--go", "all", "--only", "spotify_publish"],
                      input=_digest(io, "spotify_publish") + "\n")
    assert "no grant for youtube_publish: required inputs are missing" in r.output
    assert "no grant for site_deploy" in r.output and len(io.spawned) == 1


def _failed_deploy_state(io, **facts):
    state = new_state(io, done=("thumbnails", "spotify_publish", "wait_anchor_feed", "episode_page", "publish_site_assets", "publish_transcript"),
                      anchor_ready_at=T0.isoformat(), pushed_sha="abc", pushed_at=T0.isoformat(), **facts)
    state.transition("site_deploy", "failed", io.ctx.now(), "Amplify list-jobs: AccessDenied")
    state.save()
    return state


def test_a_plain_retry_keeps_pushed_at_when_the_remote_already_has_the_commit(io):
    """Why (W3): re-deriving pushed_at would skip the auto-build grace window and start a second Amplify build."""
    _failed_deploy_state(io)
    io.run_results["merge-base --is-ancestor abc origin/main"] = RunResult(0, "", "")
    assert runner.invoke(cli.app, ["retry", "46", "site_deploy"]).exit_code == 0
    facts = _load(io).facts
    assert facts["pushed_sha"] == "abc" and facts["pushed_at"] == T0.isoformat()


def test_a_plain_retry_forgets_the_push_when_the_remote_does_not_have_the_commit(io):
    _failed_deploy_state(io)
    io.run_results["merge-base --is-ancestor"] = RunResult(1, "", "")
    runner.invoke(cli.app, ["retry", "46", "site_deploy"])
    assert "pushed_sha" not in _load(io).facts and "pushed_at" not in _load(io).facts


def test_a_forced_retry_always_forgets_the_push_without_asking_git(io, monkeypatch):
    _failed_deploy_state(io)
    _human(monkeypatch)
    runner.invoke(cli.app, ["retry", "46", "site_deploy", "--force"])
    assert "pushed_sha" not in _load(io).facts and not any("merge-base" in " ".join(c) for c in io.ran)


def test_retry_of_site_deploy_resets_a_waiting_downstream_step_too(io, monkeypatch):
    state = new_state(io, done=("site_deploy",), amplify_job_id="100")
    state.transition("wait_amplify_build", "waiting", io.ctx.now(), "Amplify job 100 is RUNNING")
    state.save()
    _human(monkeypatch)
    runner.invoke(cli.app, ["retry", "46", "site_deploy", "--force"])
    assert _load(io).status("wait_amplify_build") == "pending"


# ---- retro: leftovers, abandon, unrelated drift ---------------------------------------------------------------------------

def test_a_crash_between_making_the_generation_and_the_ledger_entry_is_named_not_overwritten(retro_repo, monkeypatch):
    """Why (C3): a stray generation directory must give a message that says what to delete, not a traceback."""
    io = retro_repo
    monkeypatch.setattr(cli.RetroLedger, "append", lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone")))
    assert runner.invoke(cli.app, ["retro-data", "46"], catch_exceptions=True).exit_code != 0
    monkeypatch.undo()
    monkeypatch.setattr(cli, "context_factory", lambda episode: io.ctx)
    leftover = state_path(46, io.repo).with_name("SIB_E46_release_state.retro_before") / "1"
    assert leftover.exists()                                               # renamed into place, never referenced
    r = runner.invoke(cli.app, ["retro-data", "46"])
    assert r.exit_code == 2 and str(leftover) in r.output and "rm -rf" in r.output
    import shutil
    shutil.rmtree(leftover)
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0


def test_a_crash_while_writing_the_generation_leaves_only_a_tmp_directory_that_is_named(retro_repo, monkeypatch):
    io = retro_repo
    import shutil as sh
    monkeypatch.setattr(retro.shutil, "copyfile", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    runner.invoke(cli.app, ["retro-data", "46"])
    monkeypatch.undo()
    monkeypatch.setattr(cli, "context_factory", lambda episode: io.ctx)
    base = state_path(46, io.repo).with_name("SIB_E46_release_state.retro_before")
    assert (base / "1.tmp").exists() and not (base / "1").exists()          # never a half-written real generation
    r = runner.invoke(cli.app, ["retro-data", "46"])
    assert r.exit_code == 2 and "1.tmp" in r.output
    sh.rmtree(base / "1.tmp")
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0


def test_retro_abandon_needs_a_human_and_lets_a_new_retro_start(retro_repo, monkeypatch):
    io = retro_repo
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# edited\n")               # dirty, and relevant
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 1                       # cannot launder it
    assert runner.invoke(cli.app, ["retro-abandon", "46"]).exit_code == 2                    # no human
    wrong, _ = _mint(io, monkeypatch, "mark:social_drafts")                                  # a token for something else
    assert runner.invoke(cli.app, ["retro-abandon", "46"], **_with(wrong)).exit_code == 2
    token, _ = _mint(io, monkeypatch, "retro:abandon")
    assert runner.invoke(cli.app, ["retro-abandon", "46"], **_with(token)).exit_code == 0
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0                       # a new snapshot is allowed


def test_drift_outside_the_allowed_and_watched_paths_does_not_block_an_open_retro(retro_repo):
    """Why (W6): other work in the repo (here: code) is not what the retro guard is about."""
    io = retro_repo
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    (io.repo / "steps.py").write_text("someone else's work\n")
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0


def test_the_cli_has_one_gate_not_its_own_tty_check():
    """Why (W9): two TTY checks drift apart; the release CLI uses human_gate.is_human() only."""
    assert not hasattr(cli, "_stdin_tty") and not hasattr(cli, "_interactive")


# ---- round 4: drift between retros, one real tty write -------------------------------------------------------------------------

def _closed_retro(io):
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "no changes"]).exit_code == 0


def test_a_skill_edited_between_retros_blocks_the_next_retro_until_a_person_accepts_it(retro_repo, monkeypatch):
    """Why (N8): an edit made between two retros must not become the next retro's trusted baseline unseen."""
    io = retro_repo
    _closed_retro(io)
    (io.repo / ".claude/skills/sib-intake/SKILL.md").write_text("# quietly weakened\n")
    r = runner.invoke(cli.app, ["retro-data", "46"])
    assert r.exit_code == 1 and "--accept-drift" in r.output
    assert runner.invoke(cli.app, ["retro-data", "46", "--accept-drift"]).exit_code == 2       # no person
    wrong, _ = _mint(io, monkeypatch, "retro:abandon")                      # a token for another purpose
    assert runner.invoke(cli.app, ["retro-data", "46", "--accept-drift"], **_with(wrong)).exit_code == 2
    token, _ = _mint(io, monkeypatch, "retro:accept-drift")
    assert runner.invoke(cli.app, ["retro-data", "46", "--accept-drift"], **_with(token)).exit_code == 0
    assert runner.invoke(cli.app, ["retro-check", "46", "--summary", "x"]).exit_code == 0     # a baseline again
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0                         # and no drift now


def test_unrelated_changes_between_retros_are_not_drift(retro_repo):
    io = retro_repo
    _closed_retro(io)
    (io.repo / "steps.py").write_text("other work\n")
    assert runner.invoke(cli.app, ["retro-data", "46"]).exit_code == 0


def test_the_real_tty_write_reaches_the_terminal_and_not_stdout(tmp_path):
    """Why: the token must go to the controlling terminal only. Runs the real `_tty_write` in a child that has
    a pseudo-terminal as its controlling terminal while its stdout is a pipe."""
    import select
    try:
        import pty
    except ImportError:
        pytest.skip("SKIPPED: the pty module is not available, so the real /dev/tty write is NOT verified here")
    out_r, out_w = os.pipe()
    try:
        pid, master = pty.fork()
    except OSError as e:
        pytest.skip(f"SKIPPED: pty.fork is not possible here ({e}); the real /dev/tty write is NOT verified")
    if pid == 0:                                              # child: its controlling terminal is the pty
        try:
            os.dup2(out_w, 1)                                 # stdout is a pipe, as in a captured session
            ok = cli._tty_write("SECRET-TOKEN-123\n")
            os._exit(0 if ok else 3)
        except BaseException:
            os._exit(4)
    os.close(out_w)
    data = b""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.2)
        if not ready:
            continue
        try:
            chunk = os.read(master, 1024)
        except OSError:                                       # the child closed its end: EOF on Linux and macOS
            break
        if not chunk:
            break
        data += chunk
    else:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        pytest.fail("the child never finished writing to its terminal")
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, "the child could not write to /dev/tty"
    assert b"SECRET-TOKEN-123" in data                        # reached the terminal
    assert os.read(out_r, 1024) == b""                        # and nothing went to the captured stdout


def test_go_all_does_not_complain_about_steps_that_already_started(io, monkeypatch):
    """Why: `--go all` is a catch-all; a finished step is not a problem and must not be reported as one."""
    _spotify_ready(io, monkeypatch)
    _human(monkeypatch)
    first = runner.invoke(cli.app, ["advance", "46", "--go", "spotify_publish", "--only", "spotify_publish"],
                          input=_digest(io, "spotify_publish") + "\n")
    assert len(io.spawned) == 1, first.output
    again = runner.invoke(cli.app, ["advance", "46", "--go", "all", "--only", "spotify_publish"])
    assert "already started" not in again.output and "no grant for spotify_publish" not in again.output
    assert "no grant for youtube_publish" in again.output
    named = runner.invoke(cli.app, ["advance", "46", "--go", "spotify_publish", "--only", "spotify_publish"])
    assert "already started or done" in named.output                       # asking for it by name is told why
