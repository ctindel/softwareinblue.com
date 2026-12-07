"""Intake of `episode.recorded_on`: ask or confirm, never guess.

Why: the recording date is published to YouTube Studio. A calendar entry is only a suggestion, so the owner
must explicitly answer; nothing is stored from the lookup alone, a failed lookup is shown but never stops the
question, and a value already in the metadata is never asked again. All calendar traffic goes through a fake.
"""
from __future__ import annotations

import copy
import json
import os
import stat
from datetime import datetime

import pytest
import yaml
from typer.testing import CliRunner

from scripts.podcast_lib import config
from scripts.podcast_lib.calendar_lookup import CalendarLookupError
from scripts.podcast_lib.release import cli
from scripts.podcast_lib.release.state import ReleaseState, state_path
from scripts.podcast_lib.release import intake
from scripts.podcast_lib.release.intake import IntakeError, answer, checklist, missing_for
from tests.release_fakes import META, FakeIO, new_state, write_meta

runner = CliRunner()


class Cal:
    def __init__(self, items=None, error=None):
        self.items, self.error, self.argvs = items or [], error, []

    def __call__(self, argv):
        self.argvs.append(argv)
        if self.error:
            raise CalendarLookupError(self.error)
        q = json.loads(argv[4]).get("q")
        return {"items": self.items if q is None else []}


def ev(title, start, **kw):
    return {"summary": title, "status": "confirmed", "start": {"dateTime": start}, "end": {"dateTime": start}, **kw}


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.delenv("SPOTIFY_EMAIL", raising=False)
    monkeypatch.delenv("SPOTIFY_PASSWORD", raising=False)
    io = FakeIO(tmp_path)
    io.ctx.calendar_cache_dir = tmp_path / "sib-release-cache"
    return io


def lookup(io, state):
    """The owner's explicit lookup (the only code path that calls the calendar)."""
    return intake.lookup_recorded_on(io.ctx, state)


def meta_with(recorded_on=None):
    m = copy.deepcopy(META)
    m["episode"].pop("recorded_on", None)
    if recorded_on is not None:
        m["episode"]["recorded_on"] = recorded_on
    return m


def row(io, state):
    return {r["key"]: r for r in checklist(io.ctx, state)}["recorded_on"]


def yaml_text(io):
    return (io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text()


def test_a_value_already_in_the_metadata_is_ok_and_the_calendar_is_never_asked(io):
    write_meta(io, meta_with("2026-11-20"))
    io.ctx.calendar_runner = cal = Cal([ev("SIB recording", "2026-11-19T14:00:00-05:00")])
    r = row(io, new_state(io))
    assert r["status"] == "ok" and r["current"] == "2026-11-20"
    assert cal.argvs == []


def test_youtube_publish_cannot_run_without_it(io):
    write_meta(io, meta_with())
    assert "recorded_on" in missing_for(checklist(io.ctx, new_state(io)), "youtube_publish")


def test_candidates_are_shown_as_suggestions_and_ask_for_confirmation(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    r = row(io, state)
    assert r["status"] == "missing" and r["kind"] == "ask" and r["current"] is None
    assert r["suggested"] is None, "a suggestion the skill could pre-fill would be an auto-accept"
    (s,) = r["suggestions"]
    assert s["date"] == "2026-11-20" and s["title"] == "Software in Blue with Jenny White"
    assert s["reason"] and s["mentions_guest"] is True
    assert "confirm one of these or give the date" in r["prompt"]


def test_nothing_is_stored_from_the_lookup_alone(io):
    path = write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    before_yaml, before_facts = path.read_bytes(), copy.deepcopy(state.facts)
    for _ in range(3):
        assert row(io, state)["status"] == "missing"
    assert path.read_bytes() == before_yaml and state.facts == before_facts
    assert not (yaml.safe_load(yaml_text(io))["episode"].get("recorded_on"))


def test_an_explicit_answer_stores_the_date_and_stops_the_lookup(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = cal = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    res = answer(io.ctx, state, "recorded_on", "2026-11-20")
    assert res["stored_in"] == "yaml:episode.recorded_on"
    assert yaml.safe_load(yaml_text(io))["episode"]["recorded_on"] == "2026-11-20"
    n = len(cal.argvs)
    assert row(io, state)["status"] == "ok" and len(cal.argvs) == n


def test_the_owner_may_give_a_date_that_is_not_a_suggestion(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    answer(io.ctx, new_state(io), "recorded_on", "2026-11-18")
    assert yaml.safe_load(yaml_text(io))["episode"]["recorded_on"] == "2026-11-18"


def test_nothing_found_says_so_plainly_and_asks_for_the_date(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([])
    state = new_state(io)
    lookup(io, state)
    r = row(io, state)
    assert r["status"] == "missing" and r["suggestions"] == []
    assert "found nothing" in r["note"] and "2026-07-11" in r["note"]
    assert "give the date" in r["prompt"] and "YYYY-MM-DD" in r["prompt"]


def test_a_lookup_failure_is_loud_in_the_row_but_still_asks(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal(error="gws calendar events list failed: API_TOKEN=abc123secret")
    state = new_state(io)
    lookup(io, state)
    r = row(io, state)
    assert r["status"] == "missing" and r["suggestions"] == []
    assert "calendar lookup failed" in r["note"] and "abc123secret" not in json.dumps(r)
    assert "give the date" in r["prompt"]
    answer(io.ctx, new_state(io), "recorded_on", "2026-11-20")  # asking is not blocked


def test_an_unconfigured_lookup_refuses_loudly_and_the_row_says_no_lookup_was_run(io):
    write_meta(io, meta_with())
    assert io.ctx.calendar_runner is None
    state = new_state(io)
    with pytest.raises(IntakeError, match="not configured"):
        lookup(io, state)
    r = row(io, state)
    assert "no lookup run yet" in r["note"] and "give the date" in r["prompt"] and r["suggestions"] == []


def test_without_a_posting_date_the_explicit_lookup_refuses_and_makes_no_call(io):
    m = meta_with()
    del m["episode"]["posting_date"]
    write_meta(io, m)
    io.ctx.calendar_runner = cal = Cal()
    with pytest.raises(IntakeError, match="posting_date"):
        lookup(io, new_state(io))
    assert cal.argvs == []


# ---- F-1: the lookup is explicit and cached, never part of intake/advance/status ----------------------

def test_plain_checklist_status_intake_and_advance_make_zero_calendar_calls(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = cal = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    for argv in (["intake", "46"], ["intake", "46", "--json"], ["advance", "46", "--json"], ["status", "46"],
                 ["status", "46", "--json"]):
        runner.invoke(cli.app, argv)
    assert cal.argvs == [], "a tick must never spawn gws"
    assert "no lookup run yet" in json.dumps(json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout))


def test_the_explicit_command_makes_exactly_one_lookup_and_stores_nothing_in_the_metadata(cli_io):
    path = write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = cal = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    before = path.read_bytes()
    r = runner.invoke(cli.app, ["lookup-recorded-on", "46"])
    assert r.exit_code == 0 and "2026-11-20" in r.stdout and "nothing is stored" in r.stdout
    assert len(cal.argvs) == 5, "one lookup = the five agreed queries, once"
    assert path.read_bytes() == before
    out = runner.invoke(cli.app, ["intake", "46"]).stdout
    assert "Software in Blue with Jenny White" in out and len(cal.argvs) == 5


def test_the_explicit_command_without_a_configured_runner_exits_1(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    r = runner.invoke(cli.app, ["lookup-recorded-on", "46"])
    assert r.exit_code == 1 and "not configured" in (r.stdout + r.stderr)


def test_the_cache_is_private_atomic_and_outside_the_repo(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    lookup(io, new_state(io))
    files = list(io.ctx.calendar_cache_dir.iterdir())
    assert [f.name for f in files] == ["Episode46-recorded_on.json"], "no stray temp file"
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(io.ctx.calendar_cache_dir.stat().st_mode) == 0o700
    assert io.repo not in files[0].parents
    data = json.loads(files[0].read_text())
    assert data["fetched_at"] and data["candidates"][0]["date"] == "2026-11-20"


def test_a_cached_lookup_expires_after_24_hours(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    io.clock.tick(24 * 3600 - 5)
    assert len(row(io, state)["suggestions"]) == 1
    io.clock.tick(10)
    r = row(io, state)
    assert r["suggestions"] == [] and "older than 24h" in r["note"] and "lookup-recorded-on" in r["note"]


def test_a_cache_for_another_guest_or_posting_date_is_not_shown(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    m = meta_with()
    m["episode"]["guest"]["full_name"] = "Someone Else"
    write_meta(io, m)
    r = row(io, state)
    assert r["suggestions"] == [] and "no lookup run yet" in r["note"]


def test_a_cache_file_with_loose_permissions_is_ignored(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
    lookup(io, state)
    (io.ctx.calendar_cache_dir / "Episode46-recorded_on.json").chmod(0o644)
    assert row(io, state)["suggestions"] == []


def test_the_note_says_which_command_to_run(io):
    write_meta(io, meta_with())
    r = row(io, new_state(io))
    assert ("run `python3 -m scripts.podcast_lib.release lookup-recorded-on 46`") in r["note"]
    assert "give the date" in r["prompt"]


def test_proximity_uses_the_master_video_modification_date(io, tmp_path):
    write_meta(io, meta_with())
    video = tmp_path / "final.mp4"
    video.write_bytes(b"x")
    ts = datetime(2026, 11, 26, 12, 0).timestamp()
    os.utime(video, (ts, ts))
    state = new_state(io)
    state.facts["master_video"] = str(video)
    io.ctx.calendar_runner = Cal([ev("Podcast recording", "2026-11-02T10:00:00-05:00"),
                                  ev("Podcast recording", "2026-11-25T10:00:00-05:00")])
    lookup(io, state)
    assert [s["date"] for s in row(io, state)["suggestions"]] == ["2026-11-25", "2026-11-02"]


@pytest.mark.parametrize("value", ["", "yes", "2026-13-01", "11/20/2026", "2026-12-06", "2026-12-09", "confirm 1"])
def test_a_bad_answer_is_rejected_and_nothing_is_written(io, value):
    path = write_meta(io, meta_with())
    before = path.read_bytes()
    with pytest.raises(IntakeError):
        answer(io.ctx, new_state(io), "recorded_on", value)  # future (clock is 2026-12-05) or after posting date
    assert path.read_bytes() == before


def test_answering_recorded_on_leaves_every_go_untouched(io):
    write_meta(io, meta_with())
    state = new_state(io)
    before = copy.deepcopy(state.grants.granted())
    answer(io.ctx, state, "recorded_on", "2026-11-20")
    assert state.grants.granted() == before


# ---- CLI surfaces ---------------------------------------------------------------------------------------

@pytest.fixture
def cli_io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    io.ctx.calendar_cache_dir = tmp_path / "sib-release-cache"
    monkeypatch.setattr(cli, "context_factory", lambda episode: io.ctx)
    return io


def test_intake_text_output_shows_the_suggestions_and_the_note(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    lookup(cli_io, ReleaseState.load(state_path(46, cli_io.repo), grants_dir=cli_io.ctx.grants_dir))
    out = runner.invoke(cli.app, ["intake", "46"]).stdout
    assert "recorded_on" in out and "2026-11-20" in out and "Software in Blue with Jenny White" in out
    assert "confirm one of these or give the date" in out


def test_intake_json_carries_suggestions_and_note(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = Cal(error="boom")
    lookup(cli_io, ReleaseState.load(state_path(46, cli_io.repo), grants_dir=cli_io.ctx.grants_dir))
    data = json.loads(runner.invoke(cli.app, ["intake", "46", "--json"]).stdout)
    r = next(x for x in data["open"] if x["key"] == "recorded_on")
    assert r["suggestions"] == [] and "boom" in r["note"]


def test_status_shows_recorded_on_in_text_and_json(cli_io):
    write_meta(cli_io, meta_with("2026-11-20"))
    new_state(cli_io)
    assert json.loads(runner.invoke(cli.app, ["status", "46", "--json"]).stdout)["recorded_on"] == "2026-11-20"
    assert "recorded_on: 2026-11-20" in runner.invoke(cli.app, ["status", "46"]).stdout


def test_status_says_recorded_on_is_unset_instead_of_hiding_it(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    assert json.loads(runner.invoke(cli.app, ["status", "46", "--json"]).stdout)["recorded_on"] is None
    assert "recorded_on: (not set" in runner.invoke(cli.app, ["status", "46"]).stdout


def test_the_skill_and_schema_doc_describe_ask_or_confirm_and_the_calendar_risk():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    skill = (root / ".claude/skills/sib-intake/SKILL.md").read_text()
    for needle in ("recorded_on", "confirm one of these or give the date", "Never guess", "docs/podcast-episode-metadata.md",
                   "credentials.enc", "SIB_CALENDAR_GWS_CONFIG"):
        assert needle in skill, needle
    doc = (root / "docs/podcast-episode-metadata.md").read_text()
    from scripts.podcast_lib import episode_schema
    for key in episode_schema.YOUTUBE_FIELDS:
        assert f"`{key}`" in doc, f"schema doc must describe youtube.{key}"


# ---- F-2/F-7/F-15: an unquoted YAML date is normalised to an ISO string at the source ---------------------

def _write_raw(io, recorded_line):
    p = io.repo / "episodes" / "Episode46" / "SIB_E46_metadata.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    m = meta_with()
    text = yaml.safe_dump(m, sort_keys=False).replace("  number: 46\n", "  number: 46\n" + recorded_line + "\n", 1)
    p.write_text(text)
    assert isinstance(yaml.safe_load(text)["episode"]["recorded_on"], __import__("datetime").date)


def test_an_unquoted_date_survives_status_json_intake_json_and_the_accessor(cli_io):
    _write_raw(cli_io, "  recorded_on: 2026-11-20")
    new_state(cli_io)
    r = runner.invoke(cli.app, ["status", "46", "--json"])
    assert r.exit_code == 0 and json.loads(r.stdout)["recorded_on"] == "2026-11-20"
    r = runner.invoke(cli.app, ["intake", "46", "--json"])
    data = json.loads(r.stdout)
    assert "recorded_on" in data["ok"]
    from scripts.podcast_lib.episode_schema import youtube_settings
    meta = yaml.safe_load((cli_io.repo / "episodes/Episode46/SIB_E46_metadata.yaml").read_text())
    assert youtube_settings(meta).recorded_on == "2026-11-20"
    assert "recorded_on: 2026-11-20" in runner.invoke(cli.app, ["status", "46"]).stdout


def test_load_meta_gives_a_string_not_a_date(io):
    _write_raw(io, "  recorded_on: 2026-11-20")
    assert intake.load_meta(io.ctx)["episode"]["recorded_on"] == "2026-11-20"


def test_answering_another_field_does_not_rewrite_an_unquoted_date(io):
    _write_raw(io, "  recorded_on: 2026-11-20")
    answer(io.ctx, new_state(io), "tagline", "A new tagline")
    assert "recorded_on: 2026-11-20" in yaml_text(io)


# ---- F-3/F-10: a stored value is revalidated like an answer ---------------------------------------------

@pytest.mark.parametrize("stored,why", [("2099-01-01", "future"), ("2026-12-06", "future"), ("2026-12-09", "posting"),
                                        ("not-a-date", "YYYY-MM-DD")])
def test_a_hand_edited_bad_stored_date_is_invalid_not_ok(io, stored, why):
    write_meta(io, meta_with(stored))
    r = row(io, new_state(io))
    assert r["status"] == "invalid" and r["error"], stored
    assert "recorded_on" in missing_for(checklist(io.ctx, new_state(io)), "youtube_publish")


def test_a_stored_date_after_the_posting_date_is_invalid_even_if_in_the_past(io):
    m = meta_with("2026-12-03")
    m["episode"]["posting_date"] = "2026-12-01"
    write_meta(io, m)
    assert row(io, new_state(io))["status"] == "invalid"


def test_answer_rejects_a_date_after_the_posting_date_even_if_in_the_past(io):
    m = meta_with()
    m["episode"]["posting_date"] = "2026-12-01"
    path = write_meta(io, m)
    before = path.read_bytes()
    with pytest.raises(IntakeError, match="posting date"):
        answer(io.ctx, new_state(io), "recorded_on", "2026-12-03")
    assert path.read_bytes() == before
    answer(io.ctx, new_state(io), "recorded_on", "2026-12-01")  # the posting date itself is allowed


def test_a_valid_stored_date_stays_ok(io):
    write_meta(io, meta_with("2026-11-20"))
    assert row(io, new_state(io))["status"] == "ok"


# ---- F-6: recorded_on gates ONLY youtube_publish ----------------------------------------------------------

def test_recorded_on_gates_only_youtube_publish(io):
    write_meta(io, meta_with())
    item = intake._BY_KEY["recorded_on"]
    assert item.steps == ("youtube_publish",)
    rows = checklist(io.ctx, new_state(io))
    for step in ("transcribe", "episode_page", "thumbnails", "guest_page", "spotify_publish", "site_deploy"):
        assert "recorded_on" not in missing_for(rows, step), step
    assert "recorded_on" not in {r["key"] for r in checklist(io.ctx, new_state(io), steps={"transcribe"})}
