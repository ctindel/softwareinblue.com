from __future__ import annotations

from datetime import timedelta

from scripts.podcast_lib.release.advance import Outcome, Step, advance
from scripts.podcast_lib.release.state import ReleaseState
from tests.release_fakes import T0, FakeIO


def _done(ctx, state, go):
    return Outcome("done", "ok")


class Counter:
    """A step whose outcomes are scripted and whose real runs are counted."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.real_runs = 0

    def __call__(self, ctx, state, go):
        if not go:
            return Outcome("blocked_on_user", "would publish")
        self.real_runs += 1
        return self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]


def _setup(tmp_path, steps):
    io = FakeIO(tmp_path)
    state = ReleaseState.new(tmp_path / "state.json", 46, [s.name for s in steps], T0, grants_dir=io.ctx.grants_dir)
    return io, state


def test_steps_run_in_dependency_order_and_finish_with_exit_0(tmp_path):
    steps = [Step("a", "g", _done), Step("b", "g", _done, deps=("a",))]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 0 and r.wake_in is None
    assert ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir).status("b") == "done"


def test_step_does_not_run_before_its_dependency_is_done(tmp_path):
    """Site deploy must never run while the Anchor wait is still waiting."""
    wait, deploy = Counter(Outcome("waiting", "not yet")), Counter(Outcome("done"))
    steps = [Step("wait_anchor", "g", wait), Step("deploy", "g", deploy, deps=("wait_anchor",))]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 3 and deploy.real_runs == 0
    assert r.steps[1]["message"] == "waiting on: wait_anchor"


def test_independent_branch_proceeds_while_another_waits(tmp_path):
    steps = [Step("yt_wait", "g", Counter(Outcome("waiting"))), Step("spotify", "g", _done)]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx)
    assert state.status("spotify") == "done" and state.status("yt_wait") == "waiting"


def test_external_step_never_acts_without_go_and_asks_the_user(tmp_path):
    pub = Counter(Outcome("done"))
    steps = [Step("publish", "g", pub, external=True)]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx)
    assert pub.real_runs == 0
    assert state.status("publish") == "blocked_on_user"
    assert r.exit_code == 5 and r.needs_user == ["go_publish"]
    assert "would publish" in r.steps[0]["message"]


def test_go_is_persisted_so_later_loop_ticks_need_no_flag(tmp_path):
    pub = Counter(Outcome("waiting"), Outcome("done"))
    steps = [Step("publish", "g", pub, external=True, poll_s=60)]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, go=["publish"])
    io.clock.tick(61)
    r = advance(ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir), steps, io.ctx)  # no --go on this tick
    assert r.exit_code == 0 and pub.real_runs == 2


def test_probe_short_circuits_so_nothing_is_published_twice(tmp_path):
    pub = Counter(Outcome("done"))
    steps = [Step("publish", "g", pub, external=True,
                  probe=lambda ctx, state: Outcome("done", "already on the feed"))]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx, go=["all"])
    assert r.exit_code == 0 and pub.real_runs == 0


def test_missing_input_blocks_on_user_instead_of_running_or_spinning(tmp_path):
    work = Counter(Outcome("done"))
    steps = [Step("guest_page", "g", work)]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx, missing=lambda s: ["guest_bio"])
    assert work.real_runs == 0 and r.exit_code == 5
    assert r.needs_user == ["guest_bio"] and r.wake_in == 1800
    # once answered, the same step runs
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 0 and r.needs_user == []


def test_user_is_notified_once_per_set_of_needs_not_every_tick(tmp_path):
    steps = [Step("guest_page", "g", _done)]
    io, state = _setup(tmp_path, steps)
    need = lambda s: ["guest_bio"]
    assert advance(state, steps, io.ctx, missing=need).notify is True
    assert advance(state, steps, io.ctx, missing=need).notify is False
    assert advance(state, steps, io.ctx, missing=lambda s: ["guest_bio", "tagline"]).notify is True


def test_waiting_plus_needs_user_keeps_polling_at_normal_cadence(tmp_path):
    steps = [Step("wait", "g", Counter(Outcome("waiting"))), Step("page", "g", _done)]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx, missing=lambda s: ["guest_bio"] if s.name == "page" else [])
    assert r.exit_code == 3 and r.needs_user == ["guest_bio"] and r.wake_in == 300


def test_waiting_step_is_not_polled_before_next_check_at(tmp_path):
    wait = Counter(Outcome("waiting"))
    steps = [Step("wait", "g", wait, poll_s=300)]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx)
    io.clock.tick(100)
    r = advance(state, steps, io.ctx)
    assert wait.real_runs == 1 and r.wake_in == 200
    io.clock.tick(200)
    advance(state, steps, io.ctx)
    assert wait.real_runs == 2


def test_wake_is_clamped_between_60_and_300_seconds(tmp_path):
    steps = [Step("a", "g", Counter(Outcome("waiting", next_check_in=5))),
             Step("b", "g2", Counter(Outcome("waiting", next_check_in=7200)))]
    io, state = _setup(tmp_path, steps)
    assert advance(state, steps, io.ctx, only=["a"]).wake_in == 60
    assert advance(state, steps, io.ctx, only=["g2"]).wake_in == 300


def test_timeout_turns_waiting_into_failed_naming_the_link(tmp_path):
    steps = [Step("wait", "g", Counter(Outcome("waiting", "episode 46 not in feed")),
                  timeout_s=600, poll_s=300, link="Anchor feed")]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx)
    io.clock.tick(301)
    assert advance(state, steps, io.ctx).exit_code == 3
    io.clock.tick(301)
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 1
    assert r.steps[0]["message"].startswith("Anchor feed: timed out") and "not in feed" in r.steps[0]["message"]


def test_exception_becomes_a_saved_failure_and_stops_dependents(tmp_path):
    def boom(ctx, state, go):
        raise RuntimeError("selector not found")
    after = Counter(Outcome("done"))
    steps = [Step("spotify", "g", boom, link="Spotify publish"), Step("next", "g", after, deps=("spotify",))]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 1 and after.real_runs == 0
    saved = ReleaseState.load(state.path, grants_dir=io.ctx.grants_dir)
    assert saved.step("spotify")["message"] == "Spotify publish: RuntimeError: selector not found"


def test_failed_step_is_not_retried_automatically(tmp_path):
    pub = Counter(Outcome("failed", "rc=1"))
    steps = [Step("publish", "g", pub)]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx)
    advance(state, steps, io.ctx)
    assert pub.real_runs == 1


def test_integration_pending_block_is_exit_4(tmp_path):
    steps = [Step("clips", "g", Counter(Outcome("blocked", "integration pending")))]
    io, state = _setup(tmp_path, steps)
    assert advance(state, steps, io.ctx).exit_code == 4


def test_only_restricts_to_a_group_and_leaves_other_steps_untouched(tmp_path):
    other = Counter(Outcome("done"))
    steps = [Step("a", "prepare", _done), Step("b", "publish", other)]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx, only=["prepare"])
    assert r.exit_code == 0 and other.real_runs == 0 and [s["step"] for s in r.steps] == ["a"]


def test_facts_from_a_step_are_available_to_later_steps(tmp_path):
    steps = [Step("a", "g", lambda c, s, go: Outcome("done", facts={"youtube_id": "X"})),
             Step("b", "g", lambda c, s, go: Outcome("done", s.facts["youtube_id"]), deps=("a",))]
    io, state = _setup(tmp_path, steps)
    r = advance(state, steps, io.ctx)
    assert r.steps[1]["message"] == "X"


# ---- go gate on every entry ---------------------------------------------------

def test_go_gate_also_stops_an_external_step_that_is_already_waiting(tmp_path):
    """A waiting/running step without a grant (revoked or tampered state) must not be polled or re-run."""
    pub = Counter(Outcome("waiting"))
    steps = [Step("publish", "g", pub, external=True)]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, go=["publish"])
    assert pub.real_runs == 1 and state.status("publish") == "waiting"
    state.revoke_go("publish")
    io.clock.tick(400)
    r = advance(state, steps, io.ctx)
    assert pub.real_runs == 1 and r.exit_code == 5 and r.needs_user == ["go_publish"]


def test_go_grant_is_saved_before_the_steps_run(tmp_path):
    seen = {}

    def step(ctx, state, go):
        if go:
            seen["on_disk"] = ReleaseState.load(state.path, grants_dir=state.grants_dir).has_go("publish")
        return Outcome("done")
    steps = [Step("publish", "g", step, external=True)]
    io, state = _setup(tmp_path, steps)
    state.save()
    advance(state, steps, io.ctx, go=["publish"])
    assert seen["on_disk"] is True


# ---- scoped runs ------------------------------------------------------------------

def test_scoped_run_whose_dependency_waits_outside_the_selection_is_waiting_not_blocked(tmp_path):
    steps = [Step("wait_anchor", "publish-episode", Counter(Outcome("waiting")), poll_s=120),
             Step("deploy", "publish-site", _done, deps=("wait_anchor",))]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, only=["publish-episode"])
    io.clock.tick(30)
    r = advance(state, steps, io.ctx, only=["publish-site"])
    assert r.exit_code == 3 and r.wake_in == 90   # the dependency's own next_check_at
    assert r.steps[0]["message"] == "waiting on: wait_anchor"


def test_scoped_run_behind_a_pending_chain_that_ends_in_a_wait_is_waiting(tmp_path):
    steps = [Step("a", "g1", Counter(Outcome("waiting"))), Step("b", "g2", _done, deps=("a",)),
             Step("c", "g3", _done, deps=("b",))]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, only=["g1"])
    assert advance(state, steps, io.ctx, only=["g3"]).exit_code == 3


def test_scoped_run_behind_a_missing_integration_stays_blocked(tmp_path):
    steps = [Step("a", "g1", Counter(Outcome("blocked", "integration pending"))),
             Step("b", "g2", _done, deps=("a",))]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, only=["g1"])
    assert advance(state, steps, io.ctx, only=["g2"]).exit_code == 4


# ---- scheduled publish timeouts -------------------------------------------------------

def test_timeout_is_measured_from_the_scheduled_publish_time_not_from_first_wait(tmp_path):
    """A publish scheduled 3 days out must not time out a 24h wait on day 1."""
    when = (T0 + timedelta(days=3)).isoformat()
    steps = [Step("wait", "g", Counter(Outcome("waiting", "not yet")), timeout_s=24 * 3600, poll_s=300,
                  link="Anchor feed", not_before=lambda st: st.facts.get("publish_at"))]
    io, state = _setup(tmp_path, steps)
    state.facts["publish_at"] = when
    advance(state, steps, io.ctx)
    io.clock.tick(2 * 24 * 3600)           # 2 days in, still before the publish time
    assert advance(state, steps, io.ctx).exit_code == 3
    io.clock.tick(24 * 3600 + 24 * 3600)   # 24h after the publish time
    assert advance(state, steps, io.ctx).exit_code == 3
    io.clock.tick(3600 + 301)              # past 24h after publish
    r = advance(state, steps, io.ctx)
    assert r.exit_code == 1 and r.steps[0]["message"].startswith("Anchor feed: timed out")


# ---- escalation ---------------------------------------------------------------------------

def test_user_is_re_notified_every_4h_while_the_same_questions_stay_open(tmp_path):
    steps = [Step("guest_page", "g", _done)]
    io, state = _setup(tmp_path, steps)
    need = lambda s: ["guest_bio"]
    assert advance(state, steps, io.ctx, missing=need).notify is True
    io.clock.tick(3 * 3600)
    assert advance(state, steps, io.ctx, missing=need).notify is False
    io.clock.tick(3600 + 1)
    assert advance(state, steps, io.ctx, missing=need).notify is True


def test_wakes_stop_after_a_day_blocked_on_the_user_and_the_report_says_so(tmp_path):
    steps = [Step("guest_page", "g", _done)]
    io, state = _setup(tmp_path, steps)
    need = lambda s: ["guest_bio"]
    assert advance(state, steps, io.ctx, missing=need).wake_in == 1800
    io.clock.tick(23 * 3600)
    assert advance(state, steps, io.ctx, missing=need).wake_in == 1800
    io.clock.tick(2 * 3600)
    r = advance(state, steps, io.ctx, missing=need)
    assert r.exit_code == 5 and r.wake_in is None and "no more wakes" in r.note
    assert advance(state, steps, io.ctx).exit_code == 0       # answering resumes normally
    assert "blocked_since" not in state.data


# ---- scoped runs behind a blocked or failed dependency (round 2) -----------------------------------------

def test_scoped_run_behind_a_dependency_blocked_on_the_user_asks_the_user_exit_5(tmp_path):
    steps = [Step("a", "g1", _done), Step("b", "g2", _done, deps=("a",))]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, only=["g1"], missing=lambda s: ["guest_bio"])     # a is blocked on the user
    r = advance(state, steps, io.ctx, only=["g2"])
    assert r.exit_code == 5 and r.needs_user == ["guest_bio"] and r.wake_in == 1800


def test_scoped_run_behind_a_failed_dependency_is_exit_1(tmp_path):
    steps = [Step("a", "g1", Counter(Outcome("failed", "boom"))), Step("b", "g2", _done, deps=("a",))]
    io, state = _setup(tmp_path, steps)
    advance(state, steps, io.ctx, only=["g1"])
    assert advance(state, steps, io.ctx, only=["g2"]).exit_code == 1


# ---- event / history growth -------------------------------------------------------------------------------------

def test_a_blocked_on_user_step_does_not_grow_history_or_events_every_tick(tmp_path):
    steps = [Step("guest_page", "g", _done)]
    io, state = _setup(tmp_path, steps)
    need = lambda s: ["guest_bio"]
    for _ in range(30):
        advance(state, steps, io.ctx, missing=need)
        io.clock.tick(1800)
    from scripts.podcast_lib.release import events
    log = events.read(events.events_path(state.path))
    assert len(state.data["history"]) == 2 and state.data["history"][1]["count"] == 29
    assert [e["type"] for e in log].count("transition") == 1       # only the first one carried information
    assert [e["type"] for e in log].count("tick") == 30


def test_waiting_polls_still_log_until_the_events_file_gets_big(tmp_path, monkeypatch):
    from scripts.podcast_lib.release import advance as adv, events
    steps = [Step("wait", "g", Counter(Outcome("waiting", "same")), poll_s=60)]
    io, state = _setup(tmp_path, steps)
    for _ in range(3):
        advance(state, steps, io.ctx)
        io.clock.tick(61)
    assert [e["type"] for e in events.read(events.events_path(state.path))].count("transition") == 3
    monkeypatch.setattr(adv, "EVENTS_SOFT_CAP", 10)
    for _ in range(3):
        advance(state, steps, io.ctx)
        io.clock.tick(61)
    assert [e["type"] for e in events.read(events.events_path(state.path))].count("transition") == 3
