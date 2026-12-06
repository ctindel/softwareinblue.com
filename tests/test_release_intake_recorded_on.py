"""Intake of `episode.recorded_on`: ask or confirm, never guess.

Why: the recording date is published to YouTube Studio. A calendar entry is only a suggestion, so the owner
must explicitly answer; nothing is stored from the lookup alone, a failed lookup is shown but never stops the
question, and a value already in the metadata is never asked again. All calendar traffic goes through a fake.
"""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime

import pytest
import yaml
from typer.testing import CliRunner

from scripts.podcast_lib import config
from scripts.podcast_lib.calendar_lookup import CalendarLookupError
from scripts.podcast_lib.release import cli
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
    return FakeIO(tmp_path)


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
    r = row(io, new_state(io))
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
    before_yaml, before_facts = path.read_bytes(), copy.deepcopy(state.facts)
    for _ in range(3):
        assert row(io, state)["status"] == "missing"
    assert path.read_bytes() == before_yaml and state.facts == before_facts
    assert not (yaml.safe_load(yaml_text(io))["episode"].get("recorded_on"))


def test_an_explicit_answer_stores_the_date_and_stops_the_lookup(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = cal = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    state = new_state(io)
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
    r = row(io, new_state(io))
    assert r["status"] == "missing" and r["suggestions"] == []
    assert "found nothing" in r["note"] and "2026-07-11" in r["note"]
    assert "give the date" in r["prompt"] and "YYYY-MM-DD" in r["prompt"]


def test_a_lookup_failure_is_loud_in_the_row_but_still_asks(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = Cal(error="gws calendar events list failed: API_TOKEN=abc123secret")
    r = row(io, new_state(io))
    assert r["status"] == "missing" and r["suggestions"] == []
    assert "calendar lookup failed" in r["note"] and "abc123secret" not in json.dumps(r)
    assert "give the date" in r["prompt"]
    answer(io.ctx, new_state(io), "recorded_on", "2026-11-20")  # asking is not blocked


def test_an_unconfigured_lookup_is_stated_and_still_asks(io):
    write_meta(io, meta_with())
    assert io.ctx.calendar_runner is None
    r = row(io, new_state(io))
    assert "not configured" in r["note"] and "give the date" in r["prompt"] and r["suggestions"] == []


def test_without_a_posting_date_no_lookup_is_made(io):
    m = meta_with()
    del m["episode"]["posting_date"]
    write_meta(io, m)
    io.ctx.calendar_runner = cal = Cal()
    r = row(io, new_state(io))
    assert cal.argvs == [] and "posting_date" in r["note"] and r["status"] == "missing"


def test_the_lookup_runs_once_per_context_not_once_per_checklist(io):
    write_meta(io, meta_with())
    io.ctx.calendar_runner = cal = Cal()
    state = new_state(io)
    row(io, state)
    n = len(cal.argvs)
    row(io, state)
    assert n > 0 and len(cal.argvs) == n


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
    monkeypatch.setattr(cli, "context_factory", lambda episode: io.ctx)
    return io


def test_intake_text_output_shows_the_suggestions_and_the_note(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = Cal([ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    out = runner.invoke(cli.app, ["intake", "46"]).stdout
    assert "recorded_on" in out and "2026-11-20" in out and "Software in Blue with Jenny White" in out
    assert "confirm one of these or give the date" in out


def test_intake_json_carries_suggestions_and_note(cli_io):
    write_meta(cli_io, meta_with())
    new_state(cli_io)
    cli_io.ctx.calendar_runner = Cal(error="boom")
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
