"""asana_tracking: schedule, VA selection, task tree, idempotent apply, URL gate, verify gate.

Everything runs against tests/asana_fakes.FakeAsana (httpx.MockTransport). No network.
"""
from __future__ import annotations

import io
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib.asana_client import AsanaClient, AsanaError, OutcomeUnknown
from tests.asana_fakes import FakeAsana, USER_GID

TOKEN = "PAT-SENTINEL-0123456789abcdef"
TODAY = date(2026, 12, 5)
# explicit schedule flags: the tool hardcodes no episode or date
STD_ARGS = ["--episode", "42", "--clips", "11-20", "--start", "2026-12-14",
            "--skip-from", "2026-12-17", "--skip-to", "2026-12-31", "--release-episode", "46"]
SCHED = dict(start=date(2026, 12, 14), skip_from=date(2026, 12, 17), skip_to=date(2026, 12, 31))


# ---- fixtures ---------------------------------------------------------------

def _va_row(ep: str, clip: str, day: str, text: str = "", desc: str = "a description",
            guest: str = "Tanya Bragin", title: str = "VP at ClickHouse") -> list[str]:
    row = [""] * 15
    row[0], row[1], row[2], row[3] = ep, clip, day, "https://youtu.be/OTHbF9IeQnw"
    row[4], row[5], row[7], row[8] = guest, title, desc, text
    return row


def va_values() -> list[list[str]]:
    header = ["Episode", "Clip", "Posting Date", "Full YouTube Episode Link", "Guest Name",
              "Guest Title and Company", "YouTube Clip Link (Joanna Adds)", "Clip Description",
              "YouTube / TikTok / LinkedIn Text", "Twitter Text", "Tiktok URL", "LinkedIn Post URL",
              "YouTube URL", "Spotify", "NOTES"]
    rows = [header, _va_row("42", "1", "10/5/2026", text="PAST CLIP 1 TEXT")]
    for n in range(11, 21):
        rows.append(_va_row("42", str(n), "12/7/2026", text=f"CLIP {n} TEXT\nline two of clip {n}"))
    rows.append(_va_row("54", "Full Episode", "12/15/2026", text="HOLD FOR EPISODE 52", guest="", title=""))
    return rows


def write_episode(root: Path, ep: int = 46) -> Path:
    folder = root / f"Episode{ep}"
    folder.mkdir(parents=True)
    (folder / f"SIB_E{ep}_metadata.yaml").write_text(
        "episode:\n  guest:\n    full_name: Jenny White\n"
        f"  hugo_title: Episode {ep} | Jenny White | Strategic Account Director\nclips: []\n")
    (folder / f"SIB_E{ep}_release_state.json").write_text(
        json.dumps({"facts": {"publish_at": "2026-12-08T07:00"}}))
    return root


@pytest.fixture
def episodes(tmp_path: Path) -> Path:
    return write_episode(tmp_path / "episodes")


@pytest.fixture
def fake() -> FakeAsana:
    return FakeAsana()


def run(argv: list[str], fake: FakeAsana, episodes: Path, tmp_path: Path, *, apply: bool = False,
        va: list[list[str]] | None = None) -> tuple[int, str, str]:
    client = AsanaClient(TOKEN, writes_enabled=apply, transport=fake.transport(),
                         log_path=tmp_path / "sib-asana" / "writes.jsonl", sleep=lambda s: None)
    out, err = io.StringIO(), io.StringIO()
    import contextlib
    if argv and argv[0] in ("plan", "apply"):
        argv = [*argv, *STD_ARGS]
    with contextlib.redirect_stderr(err):
        code = at.main(argv, client=client, va_values=va if va is not None else va_values(),
                       episodes_dir=episodes, today=TODAY, out=out)
    client.close()
    return code, out.getvalue(), err.getvalue()


def complete_clip(fake: FakeAsana, n: int, ep: int = 42) -> None:
    """Simulate the user doing every post: complete each URL-bearing subtask with a valid URL."""
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == f"ep{ep}/clip{n}")
    for t in fake.tasks.values():
        if t["parent"] != parent["gid"]:
            continue
        key = at.marker_key(t["notes"])
        spec = at.spec_for_key(key)
        if spec and spec.verify:
            continue  # only verify() may complete the verify subtask
        t["completed"] = True
        if spec and spec.needs_url:
            host = spec.hosts[0]
            t["notes"] += f"\nURL: https://{host}/post/{n}"


# ---- schedule ---------------------------------------------------------------

def test_clip_post_dates_match_the_agreed_schedule():
    got = at.clip_post_dates(list(range(11, 21)), **SCHED)
    expected = {11: date(2026, 12, 14), 12: date(2026, 12, 16), 13: date(2027, 1, 4),
                14: date(2027, 1, 6), 15: date(2027, 1, 11), 16: date(2027, 1, 13),
                17: date(2027, 1, 18), 18: date(2027, 1, 20), 19: date(2027, 1, 25),
                20: date(2027, 1, 27)}
    assert got == expected


def test_skip_window_is_inclusive_and_is_config():
    # A skip window starting on the 14th pushes clip 11 to Wed 16th.
    got = at.clip_post_dates([11], start=date(2026, 12, 14), skip_from=date(2026, 12, 14), skip_to=date(2026, 12, 15))
    assert got == {11: date(2026, 12, 16)}


def test_schedule_refuses_an_empty_skip_window():
    with pytest.raises(at.TrackingError):
        at.clip_post_dates([11], start=date(2026, 12, 14), skip_from=date(2026, 12, 20), skip_to=date(2026, 12, 19))


def test_due_is_eastern_aware_and_wire_is_utc_even_under_tokyo(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        dt = at.due_at(date(2026, 12, 14), "07:00")
        assert dt.utcoffset() == timedelta(hours=-5)
        assert at.to_wire(dt) == "2026-12-14T12:00:00.000Z"
        summer = at.due_at(date(2026, 7, 1), "07:00")
        assert summer.utcoffset() == timedelta(hours=-4)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_due_refuses_a_bad_time():
    with pytest.raises(at.TrackingError):
        at.due_at(date(2026, 12, 14), "7am")


# ---- VA rows and task tree --------------------------------------------------

def test_select_uses_one_row_per_clip_and_reports_the_placeholder():
    rows = at.parse_va_rows(va_values())
    chosen, skipped = at.select_clip_rows(rows, 42, list(range(11, 21)), TODAY)
    assert sorted(chosen) == list(range(11, 21))
    assert chosen[11].text.startswith("CLIP 11 TEXT\nline two")  # newlines kept verbatim
    assert any("placeholder" in s and "row 13" in s for s in skipped)


def test_select_refuses_a_missing_clip():
    rows = at.parse_va_rows([r for r in va_values() if r[1] != "15"])
    with pytest.raises(at.TrackingError, match="clip 15"):
        at.select_clip_rows(rows, 42, list(range(11, 21)), TODAY)


def test_select_refuses_a_duplicate_clip_row():
    rows = at.parse_va_rows(va_values() + [_va_row("42", "12", "1/1/2027", text="dup")])
    with pytest.raises(at.TrackingError, match="2 rows"):
        at.select_clip_rows(rows, 42, [12], TODAY)


def test_select_refuses_an_empty_text_cell():
    rows = at.parse_va_rows([r if r[1] != "13" else _va_row("42", "13", "12/21/2026", text="")
                             for r in va_values()])
    with pytest.raises(at.TrackingError, match="no text"):
        at.select_clip_rows(rows, 42, [13], TODAY)


def test_parse_refuses_a_changed_header():
    values = va_values()
    values[0][8] = "Something else"
    with pytest.raises(at.TrackingError, match="header column 9"):
        at.parse_va_rows(values)


def test_clip_task_names_and_subtask_list_have_no_tiktok_and_no_mov(episodes):
    chosen, _ = at.select_clip_rows(at.parse_va_rows(va_values()), 42, list(range(11, 21)), TODAY)
    task = at.clip_task(42, 11, chosen[11], date(2026, 12, 14), "07:00")
    assert task.name == "Post Episode 42 clip 11"
    names = [c.name for c in task.children]
    assert len(names) == 10
    assert names[0] == ("Make SIB_E42_clip11H and clip11V world-readable "
                        "(files already in Drive Software_in_Blue/Episode42)")
    assert names[-2:] == ["Verify every post URL is recorded on its subtask", "Verify YouTube clip for E42 clip 11 is public"]
    joined = "\n".join(names)
    assert "TikTok" not in joined and ".mov" not in joined and "Upload" not in joined
    assert len({c.key for c in task.children}) == 10


def test_clip_notes_carry_the_exact_post_text_and_the_marker(episodes):
    chosen, _ = at.select_clip_rows(at.parse_va_rows(va_values()), 42, list(range(11, 21)), TODAY)
    task = at.clip_task(42, 11, chosen[11], date(2026, 12, 14), "07:00")
    assert task.notes.splitlines()[0] == "[sib-key: ep42/clip11]"
    assert chosen[11].text in task.notes
    assert "default time, adjust before approving" in task.notes


def test_release_task_is_due_eastern_on_the_release_day(episodes):
    inputs = at.release_inputs(46, episodes)
    assert (inputs.guest, inputs.publish_at.isoformat()) == ("Jenny White", "2026-12-08T07:00:00-05:00")
    task = at.release_task(46, inputs)
    assert task.name == "Release Episode 46 | Jenny White"
    assert at.to_wire(task.due) == "2026-12-08T12:00:00.000Z"


def test_release_notes_label_spotify_and_youtube_times_and_leak_no_local_path(episodes):
    write_state = episodes / "Episode46" / "SIB_E46_release_state.json"
    write_state.write_text(json.dumps({"facts": {"publish_at": "2026-12-08T07:00",
                                                 "youtube_publish_at": "2026-12-08T09:30"}}))
    task = at.release_task(46, at.release_inputs(46, episodes))
    assert "Spotify publish at 2026-12-08T07:00:00-05:00" in task.notes
    assert "YouTube publish at 2026-12-08T09:30:00-05:00" in task.notes
    assert "/Users/" not in task.notes and "Release state:" not in task.notes


def test_release_notes_omit_youtube_when_the_state_has_none(episodes):
    task = at.release_task(46, at.release_inputs(46, episodes))
    assert "YouTube publish at" not in task.notes


def test_publish_at_missing_fails_loud(tmp_path):
    root = write_episode(tmp_path / "eps")
    (root / "Episode46" / "SIB_E46_release_state.json").write_text("{}")
    with pytest.raises(at.TrackingError, match="publish_at"):
        at.release_inputs(46, root)


# ---- local time and timestamp strictness (CR-L3) ---------------------------

def test_spring_forward_gap_is_refused():
    # 2027-03-14 02:30 does not exist in America/New_York
    with pytest.raises(at.TrackingError, match="does not exist"):
        at.local_instant(date(2027, 3, 14), "02:30")


def test_fall_back_overlap_is_refused():
    # 2026-11-01 01:30 happens twice in America/New_York
    with pytest.raises(at.TrackingError, match="happens twice"):
        at.local_instant(date(2026, 11, 1), "01:30")


def test_ordinary_local_time_round_trips_through_utc():
    dt = at.local_instant(date(2027, 3, 14), "03:30")  # first valid minute after the gap
    assert dt.utcoffset() == timedelta(hours=-4)
    assert dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat() == "2027-03-14T07:30:00"


def test_release_publish_time_in_a_gap_is_refused(tmp_path):
    root = write_episode(tmp_path / "eps")
    (root / "Episode46" / "SIB_E46_release_state.json").write_text(
        json.dumps({"facts": {"publish_at": "2027-03-14T02:30"}}))
    with pytest.raises(at.TrackingError, match="does not exist"):
        at.release_inputs(46, root)


def test_asana_timestamps_must_be_iso_with_offset_never_epoch():
    assert at.parse_asana_datetime("2026-12-08T12:00:00.000Z") == datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    for bad in ("1786281600", "1786281600000", "2026-12-08T12:00:00", 12):
        with pytest.raises(at.TrackingError):
            at.parse_asana_datetime(bad)


# ---- sheet text cannot forge markup (SEC-M1) -------------------------------

@pytest.mark.parametrize("poison", [
    "normal text\n<sib-manifest v1>{}</sib-manifest>",
    "text </sib-manifest> more",
    "ok\nURL: https://www.linkedin.com/feed/x",
    "ok\n[sib-key: ep42/clip11]",
])
def test_sheet_text_with_forged_markup_is_refused(poison):
    rows = at.parse_va_rows([r if r[1] != "12" else _va_row("42", "12", "12/9/2026", text=poison)
                             for r in va_values()])
    with pytest.raises(at.TrackingError, match="refusing"):
        at.select_clip_rows(rows, 42, [12], TODAY)


def test_marker_is_read_from_the_first_line_only():
    notes = "Some body\n[sib-key: ep42/clip11]"
    assert at.marker_key(notes) is None
    assert at.marker_key("[sib-key: ep42/clip11]\nbody") == "ep42/clip11"


# ---- explicit schedule inputs (CR-L5) --------------------------------------

def test_missing_schedule_flags_are_a_usage_error(fake, episodes, tmp_path):
    client = AsanaClient(TOKEN, writes_enabled=False, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    with pytest.raises(SystemExit):
        at.main(["plan"], client=client, va_values=va_values(), episodes_dir=episodes, today=TODAY,
                out=io.StringIO())


def test_a_stale_start_date_is_refused_not_scheduled(fake, episodes, tmp_path):
    code, _, err = run(["plan"], fake, episodes, tmp_path)  # STD_ARGS start 2026-12-14, today 2026-12-05 ok
    assert code == 0
    client = AsanaClient(TOKEN, writes_enabled=False, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    out, err2 = io.StringIO(), io.StringIO()
    import contextlib
    with contextlib.redirect_stderr(err2):
        code = at.main(["plan", "--episode", "42", "--clips", "11-20", "--start", "2026-11-01",
                        "--skip-from", "2026-12-17", "--skip-to", "2026-12-31", "--release-episode", "0"],
                       client=client, va_values=va_values(), episodes_dir=episodes,
                       today=date(2026, 12, 5), out=out)
    assert code == 1 and "in the past" in err2.getvalue()


# ---- URL validation ---------------------------------------------------------

@pytest.mark.parametrize("url, hosts, ok", [
    ("https://www.linkedin.com/feed/update/urn:li:activity:1", at.LINKEDIN_HOSTS, True),
    ("https://youtu.be/OTHbF9IeQnw", at.YOUTUBE_HOSTS, True),
    ("https://www.youtube.com/shorts/abc", at.YOUTUBE_HOSTS, True),
    ("http://www.linkedin.com/x", at.LINKEDIN_HOSTS, False),
    ("https://www.youtube.com/watch?v=1", at.LINKEDIN_HOSTS, False),
    ("https://linkedin.com.evil.test/x", at.LINKEDIN_HOSTS, False),
    ("https://notlinkedin.com/x", at.LINKEDIN_HOSTS, False),
    ("https://user:pw@www.linkedin.com/x", at.LINKEDIN_HOSTS, False),
    ("https://www.linkedin.com/x y", at.LINKEDIN_HOSTS, False),
    ("", at.LINKEDIN_HOSTS, False),
])
def test_check_url(url, hosts, ok):
    if ok:
        assert at.check_url(url, hosts) == url
    else:
        with pytest.raises(at.TrackingError):
            at.check_url(url, hosts)


# ---- plan, apply, idempotency ----------------------------------------------

def test_plan_only_reads(fake, episodes, tmp_path):
    code, out, _ = run(["plan"], fake, episodes, tmp_path)
    assert code == 0
    assert fake.writes() == []
    assert "Post Episode 42 clip 11" in out
    assert "Release Episode 46 | Jenny White" in out
    assert "DEFAULT, not confirmed" in out
    assert "HOLD FOR EPISODE 52" not in out or "Skipped" in out


def test_apply_without_flag_is_a_dry_run(fake, episodes, tmp_path):
    code, out, _ = run(["apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and fake.writes() == []
    assert "DRY RUN" in out


def test_apply_creates_everything_then_second_apply_creates_nothing(fake, episodes, tmp_path):
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert "created 122" in out  # 11 parents + 111 subtasks (100 clip + 11 release)
    assert len(fake.sections) == 4
    parents = [t for t in fake.tasks.values() if t["parent"] is None]
    assert len(parents) == 11
    code2, out2, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code2 == 0
    assert "created 0" in out2 and "updated 0" in out2
    assert len(fake.tasks) == 11 + 10 * 10 + 11


def test_apply_never_completes_or_sends_completed(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for method, path, body in fake.writes():
        assert "completed" not in ((body or {}).get("data") or {}), (method, path)


def test_timeout_after_a_create_does_not_duplicate_on_rerun(fake, episodes, tmp_path):
    fake.fail("POST", "/api/1.0/tasks", "timeout_after", times=1)
    code, out, err = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1
    assert "outcome is unknown" in err or "may or may not" in err
    code2, out2, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code2 == 0
    names = [t["name"] for t in fake.tasks.values() if t["parent"] is None]
    assert len(names) == len(set(names)) == 11


def test_rerun_places_a_parent_left_without_a_section(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip12")
    parent["memberships"] = [{"project": {"gid": at.PROJECT_GID}, "section": None}]
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    section = next(s for s in fake.sections.values() if s["name"] == "Needs approval")
    assert parent["memberships"][0]["section"]["gid"] == section["gid"]


def test_rerun_never_moves_a_task_the_user_has_placed(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip12")
    scheduled = next(s for s in fake.sections.values() if s["name"] == "Scheduled")
    parent["memberships"][0]["section"] = {"gid": scheduled["gid"]}
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert parent["memberships"][0]["section"]["gid"] == scheduled["gid"]


def test_duplicate_marker_refuses_the_whole_run(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    dup = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11")
    fake.tasks["999"] = {**dup, "gid": "999", "parent": None}
    code, _, err = run(["plan"], fake, episodes, tmp_path)
    assert code == 1 and "carry marker" in err


def test_update_keeps_a_recorded_url_line(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/yt-h")
    child["notes"] = child["notes"] + "\nstale body line\nURL: https://youtu.be/abc"
    child["name"] = "stale name"
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "updated 1" in out
    assert child["name"] == "Schedule horizontal YouTube video for E42 clip 11"
    assert "stale body line" not in child["notes"]
    assert child["notes"].splitlines()[-1] == "URL: https://youtu.be/abc"


# ---- record-url and verify --------------------------------------------------

def test_record_url_refuses_parent_and_wrong_host(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    before = len(fake.writes())
    code, _, err = run(["record-url", "--key", "ep42/clip11", "--url", "https://www.linkedin.com/x"],
                       fake, episodes, tmp_path)
    assert code == 1 and "not a URL-bearing subtask" in err
    code, _, err = run(["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://www.linkedin.com/x"],
                       fake, episodes, tmp_path)
    assert code == 1 and "not an allowed host" in err
    assert len(fake.writes()) == before


def test_record_url_dry_run_writes_nothing_then_apply_records_and_completes(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    before = len(fake.writes())
    code, out, _ = run(["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://youtu.be/OTH"],
                       fake, episodes, tmp_path)
    assert code == 0 and "DRY RUN" in out and len(fake.writes()) == before
    code, out, _ = run(["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://youtu.be/OTH",
                        "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/yt-h")
    assert child["completed"] is True and "URL: https://youtu.be/OTH" in child["notes"]


def test_recording_the_same_url_again_is_a_no_op(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    args = ["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://youtu.be/one", "--apply"]
    assert run(args, fake, episodes, tmp_path, apply=True)[0] == 0
    before = len(fake.writes())
    code, out, _ = run(args, fake, episodes, tmp_path, apply=True)
    assert code == 0 and "nothing to do" in out and len(fake.writes()) == before
    child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/yt-h")
    assert child["notes"].count("URL: https://youtu.be/one") == 1


def test_record_url_refuses_a_different_second_url(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    args = ["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://youtu.be/one", "--apply"]
    assert run(args, fake, episodes, tmp_path, apply=True)[0] == 0
    code, _, err = run(["record-url", "--key", "ep42/clip11/yt-h", "--url", "https://youtu.be/two", "--apply"],
                       fake, episodes, tmp_path, apply=True)
    assert code == 1 and "different URL" in err


def test_verify_refuses_and_writes_nothing_when_a_url_is_missing(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    for t in fake.tasks.values():
        if at.marker_key(t["notes"]) == "ep42/clip11/li-co-h":
            t["notes"] = t["notes"].replace("\nURL:", "\nno:")
            t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("URL:"))
    before = len(fake.writes())
    code, out, err = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1
    assert "li-co-h: no URL recorded" in out and "NOT verified" in out
    assert len(fake.writes()) == before
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11")
    assert parent["completed"] is False


def test_verify_completes_verify_then_parent_then_moves_to_posted(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    code, out, err = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11")
    verify_child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/verify")
    assert verify_child["completed"] and parent["completed"]
    writes = [(m, p) for m, p, _ in fake.writes()]
    v_idx = next(i for i, (m, p) in enumerate(writes) if p.endswith(f"/tasks/{verify_child['gid']}"))
    p_idx = next(i for i, (m, p) in enumerate(writes) if p.endswith(f"/tasks/{parent['gid']}"))
    assert v_idx < p_idx
    posted = next(s["gid"] for s in fake.sections.values() if s["name"] == "Posted")
    assert parent["memberships"][0]["section"]["gid"] == posted


def test_verify_dry_run_changes_nothing(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    before = len(fake.writes())
    code, out, _ = run(["verify", "--key", "ep42/clip11"], fake, episodes, tmp_path)
    assert code == 0 and "DRY RUN" in out and len(fake.writes()) == before


def test_token_and_bodies_never_reach_output_or_log(fake, episodes, tmp_path):
    code, out, err = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0
    log = (tmp_path / "sib-asana" / "writes.jsonl").read_text()
    assert TOKEN not in out and TOKEN not in err and TOKEN not in log
    # the log records field names and gids, never note bodies or post text
    assert "CLIP 11 TEXT" not in log and "Post text" not in log
    assert '"fields"' in log and "notes" in log


def test_token_scrubbed_from_a_transport_error_that_echoes_it(tmp_path):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused, auth {TOKEN}")

    log = tmp_path / "sib-asana" / "writes.jsonl"
    client = AsanaClient(TOKEN, writes_enabled=True, transport=httpx.MockTransport(handler),
                         log_path=log, sleep=lambda s: None)
    with pytest.raises(OutcomeUnknown) as ei:
        client.post("/tasks", {"name": "x"}, op="create_task")
    assert TOKEN not in str(ei.value)
    assert TOKEN not in log.read_text()


def test_clips_go_to_needs_approval_and_release_to_episodes(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    section_name = {gid: s["name"] for gid, s in fake.sections.items()}
    by_key = {at.marker_key(t["notes"]): t for t in fake.tasks.values() if at.marker_key(t["notes"])}
    clip = by_key["ep42/clip11"]
    release = by_key["ep46/release"]
    assert section_name[clip["memberships"][0]["section"]["gid"]] == "Needs approval"
    assert section_name[release["memberships"][0]["section"]["gid"]] == "Episodes"


def test_update_preserves_a_mac_written_manifest_block(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/yt-h")
    manifest = '<sib-manifest v1>\n{"v":1,"episode":42,"clip":11}\n</sib-manifest>'
    child["notes"] = child["notes"] + "\n" + manifest
    child["name"] = "stale name"
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "updated 1" in out
    assert manifest in child["notes"]
    # a second apply with the manifest present is a no-op (the manifest is not part of the body)
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert "updated 0" in out


# ---- first-task checkpoint (pure mismatch rules) ----------------------------

def _checkpoint_fixture(episodes):
    chosen, _ = at.select_clip_rows(at.parse_va_rows(va_values()), 42, [11], TODAY)
    parent = at.clip_task(42, 11, chosen[11], date(2026, 12, 14), "07:00")
    sub = parent.children[0]
    parent_json = {"name": parent.name, "notes": parent.notes, "completed": False,
                   "due_at": "2026-12-14T12:00:00.000Z",
                   "memberships": [{"project": {"gid": at.PROJECT_GID}, "section": {"name": "Needs approval"}}]}
    sub_json = {"name": sub.name, "notes": sub.notes, "completed": False,
                "due_at": "2026-12-14T12:00:00.000Z", "parent": {"gid": "P1"}}
    return parent, parent_json, sub, sub_json


def test_checkpoint_passes_when_asana_matches_the_request(episodes):
    parent, pj, sub, sj = _checkpoint_fixture(episodes)
    assert at.checkpoint_problems(parent, pj, sub, sj, "P1") == []


def test_checkpoint_refuses_wrong_section(episodes):
    parent, pj, sub, sj = _checkpoint_fixture(episodes)
    pj["memberships"][0]["section"]["name"] = "Scheduled"
    assert any("section" in p for p in at.checkpoint_problems(parent, pj, sub, sj, "P1"))


def test_checkpoint_refuses_a_due_time_off_by_one_hour(episodes):
    parent, pj, sub, sj = _checkpoint_fixture(episodes)
    pj["due_at"] = "2026-12-14T11:00:00.000Z"  # 06:00 Eastern, not 07:00
    assert any("due_at" in p for p in at.checkpoint_problems(parent, pj, sub, sj, "P1"))


def test_checkpoint_refuses_a_missing_marker_and_a_completed_parent(episodes):
    parent, pj, sub, sj = _checkpoint_fixture(episodes)
    pj["notes"] = "no marker here"
    pj["completed"] = True
    problems = at.checkpoint_problems(parent, pj, sub, sj, "P1")
    assert any("marker" in p for p in problems) and any("completed" in p for p in problems)


def test_checkpoint_refuses_a_subtask_under_the_wrong_parent(episodes):
    parent, pj, sub, sj = _checkpoint_fixture(episodes)
    assert any("linked" in p for p in at.checkpoint_problems(parent, pj, sub, sj, "OTHER"))


# ---- frozen tasks: approved (Scheduled), posted, completed (CR-H3) ----------

def _put_writes_for(fake, gids):
    return [(m, p, b) for m, p, b in fake.writes() if m == "PUT" and any(p.endswith(f"/tasks/{g}") for g in gids)]


def _family_gids(fake, key_prefix):
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key_prefix)
    kids = [t["gid"] for t in fake.tasks.values() if t["parent"] == parent["gid"]]
    return [parent["gid"], *kids], parent


def _section_gid(fake, name):
    return next(s["gid"] for s in fake.sections.values() if s["name"] == name)


def test_apply_never_touches_a_parent_the_user_moved_to_scheduled(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip12")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}  # user approves
    mark = len(fake.writes())  # only writes after the approval count
    # the plan now wants a different due time for every clip: a change apply must NOT make to approved work
    code, out, _ = run(["apply", "--apply", "--time", "08:00"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    later = fake.writes()[mark:]
    assert not any(p.endswith(f"/tasks/{g}") and m == "PUT" for m, p, _ in later for g in gids)
    assert not any(m == "POST" and p.startswith(f"/api/1.0/tasks/{parent['gid']}") for m, p, _ in later)
    assert "approved or completed (not touched) 1" in out or "not touched" in out


def test_apply_never_touches_a_posted_or_completed_task(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip13")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Posted")}
    child = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip11/yt-h")
    child["completed"] = True
    child["name"] = "stale name on a completed subtask"
    mark = len(fake.writes())
    code, out, _ = run(["apply", "--apply", "--time", "08:00"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert [w for w in fake.writes()[mark:] if w[0] == "PUT" and any(w[1].endswith(f"/tasks/{g}") for g in gids)] == []
    assert child["name"] == "stale name on a completed subtask"


def test_a_frozen_parent_does_not_get_new_subtasks_either(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip14")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    for t in [t for t in fake.tasks.values() if t["parent"] == parent["gid"]]:
        del fake.tasks[t["gid"]]  # a subtask is missing under the approved parent
    mark = len(fake.writes())
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert not any(p.endswith(f"/tasks/{parent['gid']}/subtasks") for _, p, _ in fake.writes()[mark:])


# ---- checkpoint scope (CR-M8) ----------------------------------------------

def _recorder(monkeypatch):
    calls = []

    def factory(client, out):
        def check(parent, parent_gid, sub, sub_gid):
            calls.append((parent.key, sub.key))
        return check
    monkeypatch.setattr(at, "first_task_checkpoint", factory)
    return calls


def test_checkpoint_runs_for_the_first_parent_created_in_this_run(fake, episodes, tmp_path, monkeypatch):
    calls = _recorder(monkeypatch)
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert calls == [("ep46/release", "ep46/release/youtube-public")]


def test_checkpoint_does_not_run_on_a_rerun_that_creates_nothing(fake, episodes, tmp_path, monkeypatch):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    calls = _recorder(monkeypatch)
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert calls == []


def test_checkpoint_does_not_run_for_a_moved_parent_on_rerun(fake, episodes, tmp_path, monkeypatch):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    # the user has moved the release to Scheduled; a rerun that creates a NEW clip must checkpoint that clip
    release = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep46/release")
    release["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    gids, _ = _family_gids(fake, "ep42/clip15")
    for g in gids:
        del fake.tasks[g]
    calls = _recorder(monkeypatch)
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert calls == [("ep42/clip15", "ep42/clip15/drive")]


# ---- notes comparison: no churn (CR-L2) ------------------------------------

def test_notes_that_differ_only_in_whitespace_are_not_an_update(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for t in fake.tasks.values():
        if at.marker_key(t["notes"]) == "ep42/clip16":
            t["notes"] = "\r\n".join(line + "   " for line in t["notes"].splitlines()) + "\r\n\r\n"
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "updated 0" in out


# ---- manifest uniqueness (SEC-M1) ------------------------------------------

def test_two_manifest_blocks_are_refused_not_guessed_at():
    body = "[sib-key: ep42/clip1]\nx"
    notes = body + "\n<sib-manifest v1>{}</sib-manifest>\n<sib-manifest v1>{}</sib-manifest>"
    with pytest.raises(at.TrackingError, match="more than one"):
        at._with_kept(body, notes)


def test_exactly_one_manifest_block_is_kept_verbatim():
    body = "[sib-key: ep42/clip1]\nx"
    block = '<sib-manifest v1>\n{"v":1}\n</sib-manifest>'
    assert at._with_kept(body, body + "\n" + block) == body + "\n" + block


# ---- verify host check (SEC-L5) --------------------------------------------

def test_verify_refuses_a_linkedin_subtask_whose_url_is_a_youtube_link(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    for t in fake.tasks.values():
        if at.marker_key(t["notes"]) == "ep42/clip11/li-co-h":
            t["notes"] = t["notes"].replace("https://linkedin.com/post/11", "https://youtu.be/wrong-platform")
            t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("URL:"))
            t["notes"] += "\nURL: https://youtu.be/wrong-platform"
    code, out, _ = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "fails validation" in out and "li-co-h" in out


def test_checkpoint_skips_an_existing_parent_that_only_gets_a_missing_subtask(fake, episodes, tmp_path, monkeypatch):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    # clip12 exists (not approved) but lost its first subtask; clip15 is brand new. The checkpoint must
    # check the NEW parent, not the earlier existing one that merely gets a subtask back.
    gids12, _ = _family_gids(fake, "ep42/clip12")
    for g in [t["gid"] for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip12/drive"]:
        del fake.tasks[g]
    gids15, _ = _family_gids(fake, "ep42/clip15")
    for g in gids15:
        del fake.tasks[g]
    calls = _recorder(monkeypatch)
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert calls == [("ep42/clip15", "ep42/clip15/drive")]


# ---- release order (owner, 2026-12-08) -------------------------------------------------------------------------

RELEASE_ORDER = ["youtube-public", "spotify", "anchor-feed", "guest-page", "episode-page", "site-deploy",
                 "amplify-build", "podtrac-feed", "linkedin-text", "linkedin-post", "verify"]


def _release_children(episodes):
    return at.release_task(46, at.release_inputs(46, episodes)).children


def test_release_subtasks_follow_the_owner_release_order(episodes):
    """Why: Maggie drives the release top to bottom; the subtask order IS the release order the owner set."""
    assert [s.slug for s in at.RELEASE_SUBTASKS] == RELEASE_ORDER
    kids = _release_children(episodes)
    assert [c.key for c in kids] == [f"ep46/release/{s}" for s in RELEASE_ORDER]
    # numbered names, so the order reads right in Asana even when a subtask was appended to an older task
    assert [c.name.split(".", 1)[0] for c in kids] == [str(i) for i in range(1, 12)]


def test_nothing_after_the_anchor_feed_may_start_before_it(episodes):
    """Why: a site deploy before Anchor has the item publishes a Podtrac feed without the episode."""
    for s in at.RELEASE_SUBTASKS[3:]:
        assert "anchor-feed" in s.requires, s.slug
    assert at.RELEASE_BY_SLUG["youtube-public"].requires == ()
    assert set(at.RELEASE_BY_SLUG["site-deploy"].requires) >= {"anchor-feed", "episode-page"}
    deploy = next(c for c in _release_children(episodes) if c.key.endswith("/site-deploy"))
    assert ("Requires complete first: ep46/release/youtube-public, ep46/release/spotify, ep46/release/anchor-feed, "
            "ep46/release/guest-page, ep46/release/episode-page") in deploy.notes


def test_youtube_live_and_anchor_rss_come_before_any_hugo_push_or_publication():
    """Why (owner rule): the site must never be pushed, nor the episode announced, while the YouTube video it embeds
    is not public or the Anchor RSS lacks the episode."""
    for slug in ("guest-page", "episode-page", "site-deploy", "amplify-build", "podtrac-feed", "linkedin-text",
                 "linkedin-post", "verify"):
        assert {"youtube-public", "spotify", "anchor-feed"} <= set(at.RELEASE_BY_SLUG[slug].requires), slug


def test_anchor_subtask_polls_the_plain_feed_amplify_reads():
    """Why: amplify.yml curls the plain URL; a cache-busted fetch can show the item minutes before Amplify sees it."""
    amplify = (Path(__file__).resolve().parent.parent / "amplify.yml").read_text()
    assert f"curl -o /tmp/anchor_rss.xml '{at.ANCHOR_RSS_URL}'" in amplify
    done = at.RELEASE_BY_SLUG["anchor-feed"].done
    assert at.ANCHOR_RSS_URL in done and "cache" in done.lower()


def test_every_release_subtask_says_who_does_it_and_when_it_is_done(episodes):
    """Why: Maggie must never publish on YouTube/Spotify or approve the LinkedIn text; the notes are her contract."""
    human = {"youtube-public", "spotify", "linkedin-text"}
    for c in _release_children(episodes):
        lines = c.notes.splitlines()
        assert lines[0] == f"[sib-key: {c.key}]"
        slug = c.key.rsplit("/", 1)[1]
        who = next(ln for ln in lines if ln.startswith("Who: "))
        assert who.startswith("Who: HUMAN") == (slug in human), (slug, who)
        assert any(ln.startswith("Done when: ") for ln in lines), slug


def test_release_done_criteria_name_the_owner_checks():
    d = {s.slug: s.done for s in at.RELEASE_SUBTASKS}
    assert "real JPEG" in d["guest-page"] and "never rename" in d["guest-page"]
    assert "hugo/static/img/guest/" not in d["guest-page"] and "hugosite/static/img/guest/" in d["guest-page"]
    for needle in ("0.161.1", "hugo server", "/46", "YouTube id", "stop"):
        assert needle in d["episode-page"].format(ep=46, guest="x"), needle
    assert "<N>" not in d["episode-page"]
    assert "main" in d["site-deploy"]
    assert "softwareinblue.com" in d["amplify-build"]
    assert "https://softwareinblue.com/anchor_podtrac_rss.xml" in d["podtrac-feed"]
    assert "dts.podtrac.com" in d["podtrac-feed"]
    assert "LINKEDIN-POST-TEXT.md" in d["linkedin-text"]


def test_release_url_subtasks_and_their_hosts():
    """Why: a URL from the wrong platform would let verify pass a release that was never posted there."""
    url_specs = {s.slug: s.hosts for s in at.RELEASE_SUBTASKS if s.needs_url}
    assert url_specs == {"youtube-public": at.YOUTUBE_HOSTS, "spotify": at.SPOTIFY_HOSTS,
                         "linkedin-post": at.LINKEDIN_HOSTS}


def _complete(fake, key, url=None):
    t = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)
    t["completed"] = True
    if url:
        t["notes"] += f"\nURL: {url}"
    return t


def test_record_url_on_linkedin_post_refuses_wrong_host_and_open_gates(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    key = "ep46/release/linkedin-post"
    code, _, err = run(["record-url", "--key", key, "--url", "https://youtu.be/x", "--apply"],
                       fake, episodes, tmp_path, apply=True)
    assert code == 1 and "not an allowed host" in err
    url = "https://www.linkedin.com/feed/update/urn:li:activity:1/"
    code, _, err = run(["record-url", "--key", key, "--url", url, "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "ep46/release/anchor-feed" in err and "ep46/release/linkedin-text" in err
    post = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)
    assert "URL:" not in post["notes"] and not post["completed"]
    for slug in RELEASE_ORDER[:8] + ["linkedin-text"]:
        _complete(fake, f"ep46/release/{slug}")
    code, out, err = run(["record-url", "--key", key, "--url", url, "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, err
    assert post["completed"] and f"URL: {url}" in post["notes"]


def test_record_url_on_youtube_and_spotify_has_no_gate(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert run(["record-url", "--key", "ep46/release/youtube-public", "--url", "https://youtu.be/JlMeidrCi0s",
                "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    code, _, err = run(["record-url", "--key", "ep46/release/spotify", "--url", "https://youtu.be/JlMeidrCi0s",
                        "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "not an allowed host" in err
    assert run(["record-url", "--key", "ep46/release/spotify", "--url",
                "https://open.spotify.com/episode/abc", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0


def test_verify_release_requires_the_linkedin_post_url(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    _complete(fake, "ep46/release/youtube-public", "https://youtu.be/JlMeidrCi0s")
    _complete(fake, "ep46/release/spotify", "https://open.spotify.com/episode/abc")
    for slug in RELEASE_ORDER[2:9]:
        _complete(fake, f"ep46/release/{slug}")
    _complete(fake, "ep46/release/linkedin-post")       # completed by hand, no URL
    code, out, _ = run(["verify", "--key", "ep46/release", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "ep46/release/linkedin-post: no URL recorded" in out


# ---- upgrade path: a release task created with the old 17-subtask template -------------------------------------

LEGACY_SLUGS = ["transcribe", "clips", "social-drafts", "thumbnails", "youtube-publish", "site-images",
                "live-page", "sync-assets"]


def _make_old_release(fake, episodes, tmp_path):
    """Apply, then turn the release into what the old template left in Asana: legacy step subtasks present, the
    two LinkedIn subtasks absent, YouTube already done with its URL."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    parent = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep46/release")
    template = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep46/release/spotify")
    for slug in ("linkedin-text", "linkedin-post"):
        g = next(t["gid"] for t in fake.tasks.values() if at.marker_key(t["notes"]) == f"ep46/release/{slug}")
        del fake.tasks[g]
    for i, slug in enumerate(LEGACY_SLUGS):
        gid = f"9900{i}"
        fake.tasks[gid] = {**template, "gid": gid, "name": f"old {slug}", "completed": False,
                           "notes": f"[sib-key: ep46/release/{slug}]"}
    yt = _complete(fake, "ep46/release/youtube-public", "https://youtu.be/JlMeidrCi0s")
    yt["name"], yt["notes"] = "Wait until the YouTube video is public (old name)", \
        "[sib-key: ep46/release/youtube-public]\nURL: https://youtu.be/JlMeidrCi0s"
    return parent, yt


def test_old_release_task_gets_the_new_subtasks_once_and_legacy_ones_are_left_alone(fake, episodes, tmp_path):
    """Why: Ep46's release task already exists in Asana. Re-applying must add the missing steps, never touch a
    completed step or the legacy subtasks, and stay idempotent."""
    parent, yt = _make_old_release(fake, episodes, tmp_path)
    yt_before = dict(yt)
    legacy_before = {g: dict(t) for g, t in fake.tasks.items() if g.startswith("9900")}
    before = len(fake.tasks)
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert len(fake.tasks) == before + 2
    for slug in ("linkedin-text", "linkedin-post"):
        new = [t for t in fake.tasks.values() if at.marker_key(t["notes"]) == f"ep46/release/{slug}"]
        assert len(new) == 1 and new[0]["parent"] == parent["gid"]
    assert yt == yt_before
    assert {g: t for g, t in fake.tasks.items() if g.startswith("9900")} == legacy_before
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "created 0" in out and "updated 0" in out


def test_frozen_old_release_task_gets_no_new_subtasks(fake, episodes, tmp_path):
    parent, _ = _make_old_release(fake, episodes, tmp_path)
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    before = len(fake.tasks)
    code, out, _ = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert len(fake.tasks) == before


def test_verify_ignores_legacy_subtasks_and_status_still_names_them(fake, episodes, tmp_path):
    """Why: an old task's leftover engine-step subtasks are not part of the release order and must not block it."""
    _make_old_release(fake, episodes, tmp_path)
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    _complete(fake, "ep46/release/spotify", "https://open.spotify.com/episode/abc")
    for slug in RELEASE_ORDER[2:9]:
        _complete(fake, f"ep46/release/{slug}")
    _complete(fake, "ep46/release/linkedin-post", "https://www.linkedin.com/feed/update/urn:li:activity:1/")
    assert at.spec_for_key("ep46/release/transcribe") is not None
    code, out, _ = run(["status"], fake, episodes, tmp_path)
    assert code == 0 and "old transcribe" in out
    code, out, _ = run(["verify", "--key", "ep46/release", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0, out
    assert "verified" in out


def test_release_episode_without_metadata_is_refused_not_a_traceback(fake, episodes, tmp_path):
    argv = ["plan", "--episode", "42", "--clips", "11-20", "--start", "2026-12-14", "--skip-from", "2026-12-17",
            "--skip-to", "2026-12-31", "--release-episode", "47"]
    client = AsanaClient(TOKEN, writes_enabled=False, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    err = io.StringIO()
    import contextlib
    with contextlib.redirect_stderr(err):
        code = at.main(argv, client=client, va_values=va_values(), episodes_dir=episodes, today=TODAY,
                       out=io.StringIO())
    assert code == 1 and "refused: episode 47 has no metadata" in err.getvalue()


def test_plan_lists_each_release_subtask_action_in_order(fake, episodes, tmp_path):
    """Why: the owner reviews the release checklist from the dry run before anything is written."""
    code, out, _ = run(["plan"], fake, episodes, tmp_path)
    assert code == 0
    section = out.split("Release Episode 46 | Jenny White subtasks:", 1)[1]
    rows = [ln.strip() for ln in section.splitlines()[1:12]]
    assert [r.split(None, 1)[0] for r in rows] == ["create"] * 11
    assert [r.split(None, 1)[1].split(".", 1)[0] for r in rows] == [str(i) for i in range(1, 12)]


# ---- release date for an episode not yet set up (owner: Ep47 on 2027-01-12) -----------------------------------

BASE_47 = ["--episode", "42", "--clips", "11-20", "--start", "2026-12-14", "--skip-from", "2026-12-17",
           "--skip-to", "2026-12-31", "--release-episode", "47"]


def _plan_raw(argv, fake, episodes, tmp_path):
    client = AsanaClient(TOKEN, writes_enabled=False, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    out, err = io.StringIO(), io.StringIO()
    import contextlib
    with contextlib.redirect_stderr(err):
        code = at.main(["plan", *argv], client=client, va_values=va_values(), episodes_dir=episodes,
                       today=TODAY, out=out)
    return code, out.getvalue(), err.getvalue()


def test_release_date_plans_an_episode_with_no_metadata_yet(fake, episodes, tmp_path):
    """Why: the release task must exist in Asana before the episode folder does, so the date can be tracked."""
    code, out, err = _plan_raw([*BASE_47, "--release-date", "2027-01-12"], fake, episodes, tmp_path)
    assert code == 0, err
    assert "Release Episode 47 | Guest TBD" in out
    assert "2027-01-12T07:00-05:00" in out
    assert fake.writes() == []
    notes = at.release_task(47, at.release_inputs(47, episodes, release_date=date(2027, 1, 12))).notes
    assert ("Spotify publish at 2027-01-12T07:00:00-05:00 (America/New_York, DEFAULT time, adjust before approving)"
            in notes)


def test_release_time_given_is_not_marked_default(episodes):
    inputs = at.release_inputs(47, episodes, release_date=date(2027, 1, 12), release_time="09:30")
    assert inputs.publish_at.isoformat() == "2027-01-12T09:30:00-05:00"
    assert "DEFAULT" not in at.release_task(47, inputs).notes


def test_release_date_that_contradicts_the_release_state_is_refused(fake, episodes, tmp_path):
    """Why: two different publish dates for one episode is a conflict to surface, not to pick between silently."""
    argv = [*BASE_47[:-1], "46", "--release-date", "2027-01-12"]
    code, _, err = _plan_raw(argv, fake, episodes, tmp_path)
    assert code == 1 and "publish_at" in err and "2027-01-12" in err
    argv = [*BASE_47[:-1], "46", "--release-date", "2026-12-08"]
    assert _plan_raw(argv, fake, episodes, tmp_path)[0] == 0


def test_release_date_in_the_past_is_refused(fake, episodes, tmp_path):
    code, _, err = _plan_raw([*BASE_47, "--release-date", "2026-12-01"], fake, episodes, tmp_path)
    assert code == 1 and "in the past" in err



# ---- review round 1 (PR 29) -------------------------------------------------------------------------------------

def test_release_date_matching_the_state_is_not_default_and_does_not_churn_notes(episodes):
    """F-2. Why: a confirmed state time must not read 'DEFAULT, adjust before approving', and runs with and without the
    flag must produce the same notes, or apply rewrites them every time."""
    plain = at.release_inputs(46, episodes)
    flagged = at.release_inputs(46, episodes, release_date=date(2026, 12, 8))
    assert flagged == plain and not flagged.default_time
    assert at.release_task(46, flagged).notes == at.release_task(46, plain).notes


def test_release_date_without_time_compares_only_the_day_with_the_state(episodes):
    """F-3. Why: the owner gives a day; the state's time (09:00 here) is the confirmed time, not a contradiction."""
    (episodes / "Episode46" / "SIB_E46_release_state.json").write_text(
        json.dumps({"facts": {"publish_at": "2026-12-08T09:00"}}))
    inputs = at.release_inputs(46, episodes, release_date=date(2026, 12, 8))
    assert inputs.publish_at.isoformat() == "2026-12-08T09:00:00-05:00" and not inputs.default_time
    with pytest.raises(at.TrackingError, match="contradicts"):
        at.release_inputs(46, episodes, release_date=date(2026, 12, 9))
    with pytest.raises(at.TrackingError, match="contradicts"):
        at.release_inputs(46, episodes, release_date=date(2026, 12, 8), release_time="07:00")


def test_guest_page_subtask_name_carries_no_guest_name(episodes):
    """F-5. Why: a subtask planned before the metadata exists would keep 'Guest TBD' forever once completed."""
    early = at.release_task(47, at.release_inputs(47, episodes, release_date=date(2027, 1, 12)))
    late = at.release_task(46, at.release_inputs(46, episodes))
    names = [c.name for c in (*early.children, *late.children) if c.key.endswith("/guest-page")]
    assert all("TBD" not in n and "Jenny" not in n for n in names)
    early_notes = next(c.notes for c in early.children if c.key.endswith("/guest-page"))
    assert "TBD" not in early_notes


# ---- review round 2 (PR 29) -------------------------------------------------------------------------------------

def test_linkedin_post_waits_for_the_public_podtrac_feed(fake, episodes, tmp_path):
    """F-9. Why (owner rule): the episode is announced only after the site is deployed and the public feed that
    Apple Podcasts and every player read has it."""
    assert {"site-deploy", "amplify-build", "podtrac-feed"} <= set(at.RELEASE_BY_SLUG["linkedin-post"].requires)
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for slug in RELEASE_ORDER[:7] + ["linkedin-text"]:          # everything except podtrac-feed
        _complete(fake, f"ep46/release/{slug}")
    key, url = "ep46/release/linkedin-post", "https://www.linkedin.com/feed/update/urn:li:activity:1/"
    code, _, err = run(["record-url", "--key", key, "--url", url, "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "ep46/release/podtrac-feed" in err
    post = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)
    assert "URL:" not in post["notes"] and not post["completed"]


def test_site_deploy_done_text_names_every_subtask_it_requires():
    """F-10. Why: the notes Maggie reads must not say a weaker gate than the one record-url and the owner apply."""
    done = at.RELEASE_BY_SLUG["site-deploy"].done
    assert "only after subtasks 1, 2, 3, 4 and 5" in done
    assert at.RELEASE_BY_SLUG["site-deploy"].requires == ("youtube-public", "spotify", "anchor-feed", "guest-page",
                                                          "episode-page")


# ---- review round 3 (PR 29) -------------------------------------------------------------------------------------

def test_site_deploy_waits_for_the_guest_page_step():
    """F-13. Why: a push before the guest page (or its 'returning guest' close-out) ships an episode page whose guest
    link is broken."""
    assert "guest-page" in at.RELEASE_BY_SLUG["site-deploy"].requires
    assert "only after subtasks 1, 2, 3, 4 and 5" in at.RELEASE_BY_SLUG["site-deploy"].done


def test_verify_notes_require_every_release_step(episodes):
    """F-14. Why: the verify subtask's notes must not suggest it can start before steps 1 to 10 are done."""
    assert at.RELEASE_BY_SLUG["verify"].requires == tuple(RELEASE_ORDER[:10])
    v = next(c for c in _release_children(episodes) if c.key.endswith("/verify"))
    assert "Requires complete first: " + ", ".join(f"ep46/release/{s}" for s in RELEASE_ORDER[:10]) in v.notes


# ---- POSTING INFO blocks and clip routing (owner, 2026-12-13) ---------------

POSTING = ("=== POSTING INFO (added 2026-12-13) ===\nChannel: X, file SIB_E42_clip11V.mp4\n"
           "=== END POSTING INFO ===")


def _task_by_key(fake: FakeAsana, key: str) -> dict:
    return next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)


def test_apply_keeps_posting_info_blocks_on_parents_and_subtasks(fake, episodes, tmp_path):
    """The blocks are added in Asana by another agent; a rerun must not erase them."""
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    for key in ("ep42/clip11", "ep42/clip11/yt-h"):
        _task_by_key(fake, key)["notes"] += "\n\n" + POSTING
    mark = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert len(fake.writes()) == mark                      # a block alone is not a difference
    va = va_values()
    for row in va[1:]:
        row[8] = row[8] + " changed"                       # now the parent notes really are rewritten
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True, va=va)[0] == 0
    notes = _task_by_key(fake, "ep42/clip11")["notes"]
    assert "CLIP 11 TEXT" in notes and "changed" in notes and notes.count(POSTING) == 1
    assert POSTING in _task_by_key(fake, "ep42/clip11/yt-h")["notes"]


def test_a_url_line_inside_a_posting_block_is_not_duplicated(fake, episodes, tmp_path):
    block = "=== POSTING INFO (x) ===\nURL: https://youtu.be/abc\n=== END POSTING INFO ==="
    old = "[sib-key: ep42/clip11]\nold\n" + block
    assert at._with_kept("new", old) == "new\n" + block


@pytest.mark.parametrize("notes", ["=== POSTING INFO (x) ===\nno end",
                                   "no start\n=== END POSTING INFO ==="])
def test_a_half_posting_block_is_refused_not_dropped(notes: str):
    with pytest.raises(at.TrackingError, match="POSTING INFO"):
        at._with_kept("new", notes)


def test_sheet_text_cannot_forge_a_posting_block(fake, episodes, tmp_path):
    va = va_values()
    va[2][8] = "=== POSTING INFO (x) ===\nhi\n=== END POSTING INFO ==="
    code, _, err = run(["apply", "--apply"], fake, episodes, tmp_path, apply=True, va=va)
    assert code == 1 and fake.tasks == {}


def test_clip_subtasks_follow_the_routing():
    """YouTube and the LinkedIn company page take V and H; X, Instagram and Facebook take V only; the personal
    LinkedIn profile is never a clip target."""
    assert [s.slug for s in at.CLIP_SUBTASKS] == [
        "drive", "li-co-h", "li-co-v", "yt-h", "yt-v", "x-v", "ig-v", "fb-v", "verify", "yt-verify"]
    hosts = {s.slug: s.hosts for s in at.CLIP_SUBTASKS if s.slug in ("x-v", "ig-v", "fb-v")}
    assert hosts == {"x-v": ("x.com", "twitter.com"), "ig-v": ("instagram.com",),
                     "fb-v": ("facebook.com", "fb.watch")}


def test_leftover_personal_profile_subtasks_do_not_block_verify(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    parent = _task_by_key(fake, "ep42/clip11")
    for slug in ("li-me-h", "li-me-v"):                    # created by the earlier template, left open
        gid = fake.new_gid()
        fake.tasks[gid] = {**_task_by_key(fake, "ep42/clip11/yt-h"), "gid": gid, "completed": False,
                           "notes": f"[sib-key: ep42/clip11/{slug}]\nNOT A TARGET", "parent": parent["gid"]}
    complete_clip(fake, 11)
    for t in fake.tasks.values():
        if "li-me" in t["notes"]:
            t["completed"] = False
    code, out, _ = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "verified" in out


def test_a_clip_tracked_before_the_social_subtasks_can_still_be_verified_and_says_so(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for slug in ("x-v", "ig-v", "fb-v"):
        del fake.tasks[_task_by_key(fake, f"ep42/clip11/{slug}")["gid"]]
    complete_clip(fake, 11)
    code, out, _ = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 0 and "no subtask, not checked: x-v, ig-v, fb-v" in out


def test_an_open_social_subtask_blocks_verify(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    sub = _task_by_key(fake, "ep42/clip11/x-v")
    sub["completed"], sub["notes"] = False, "[sib-key: ep42/clip11/x-v]"
    code, out, _ = run(["verify", "--key", "ep42/clip11"], fake, episodes, tmp_path)
    assert code == 1 and "x-v" in out


# ---- the YouTube clip is done only when it is PUBLIC (owner, 2026-12-23): record-url without completing, and a
# final yt-verify subtask that must be complete before the parent can be verified ------------------------------

def _task(fake, key):
    return next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == key)


def _remote(fake, tmp_path):
    client = AsanaClient(TOKEN, writes_enabled=True, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    return client, at.load_remote(client)


def test_record_url_can_record_the_url_and_a_note_without_completing_and_is_idempotent(fake, episodes, tmp_path):
    """Why: a scheduled video is not a posted video; the subtask stays open until it is public."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    client, remote = _remote(fake, tmp_path)
    url, note = "https://www.youtube.com/watch?v=AAAAAAAAAAA", "Scheduled: 2026-12-28T09:00:00-05:00"
    at.record_url(client, remote, "ep42/clip11/yt-v", url, apply=True, complete=False, note=note)
    sub = _task(fake, "ep42/clip11/yt-v")
    assert f"URL: {url}" in sub["notes"] and note in sub["notes"] and sub["completed"] is False
    n = len(fake.writes())
    client, remote = _remote(fake, tmp_path)
    msg = at.record_url(client, remote, "ep42/clip11/yt-v", url, apply=True, complete=False, note=note)
    assert "nothing to do" in msg and len(fake.writes()) == n
    assert sub["notes"].count("URL:") == 1 and sub["notes"].count("Scheduled:") == 1


def test_record_url_still_completes_by_default_for_every_other_caller(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    client, remote = _remote(fake, tmp_path)
    at.record_url(client, remote, "ep42/clip11/li-co-v", "https://www.linkedin.com/feed/update/x", apply=True)
    assert _task(fake, "ep42/clip11/li-co-v")["completed"] is True


def test_new_clips_get_yt_verify_as_their_last_subtask(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for n in range(11, 21):
        assert _task(fake, f"ep42/clip{n}/yt-verify")["name"] == f"Verify YouTube clip for E42 clip {n} is public"
    created = [b for m, p, b in fake.writes() if m == "POST" and p.endswith("/subtasks")]
    clip11 = [b["data"]["notes"].split("]")[0] for b in created if "[sib-key: ep42/clip11/" in b["data"]["notes"]]
    assert clip11[-2:] == ["[sib-key: ep42/clip11/verify", "[sib-key: ep42/clip11/yt-verify"]


def test_apply_adds_yt_verify_to_an_existing_parent_once(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gone = _task(fake, "ep42/clip12/yt-verify")
    del fake.tasks[gone["gid"]]                       # a task made before this subtask existed
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert _task(fake, "ep42/clip12/yt-verify")["completed"] is False
    n = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert len(fake.writes()) == n


def test_apply_adds_yt_verify_under_an_approved_parent_that_has_a_youtube_subtask_and_touches_nothing_else(
        fake, episodes, tmp_path):
    """Why: the E42 clips were approved before this subtask existed; they still must not be completed unverified."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip14")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    del fake.tasks[_task(fake, "ep42/clip14/yt-verify")["gid"]]
    mark = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    new = fake.writes()[mark:]
    assert [(m, p.rsplit("/", 2)[-2:]) for m, p, _ in new] == [("POST", [parent["gid"], "subtasks"])]
    assert _task(fake, "ep42/clip14/yt-verify")["parent"] == parent["gid"]


def test_verify_waits_for_yt_verify_and_asks_for_apply_when_it_is_missing(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    _task(fake, "ep42/clip11/yt-verify")["completed"] = False
    code, out, _ = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "ep42/clip11/yt-verify: not complete" in out
    assert _task(fake, "ep42/clip11")["completed"] is False
    del fake.tasks[_task(fake, "ep42/clip11/yt-verify")["gid"]]
    code, out, _ = run(["verify", "--key", "ep42/clip11"], fake, episodes, tmp_path)
    assert code == 1 and "ep42/clip11/yt-verify: subtask missing (run apply)" in out


def test_apply_keeps_the_publish_at_and_alert_lines_on_a_subtask(fake, episodes, tmp_path):
    """Why: verify-public reads the scheduled time from the subtask notes; a later apply must not erase it."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    sub = _task(fake, "ep42/clip11/yt-v")
    sub["notes"] += "\nURL: https://www.youtube.com/watch?v=AAAAAAAAAAA\nScheduled: 2026-12-28T09:00:00-05:00\nALERT: x"
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert "Scheduled: 2026-12-28T09:00:00-05:00" in sub["notes"] and "ALERT: x" in sub["notes"]


def test_verify_refuses_to_post_a_parent_while_a_youtube_subtask_is_open_even_if_yt_verify_is_complete(
        fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    complete_clip(fake, 11)
    _task(fake, "ep42/clip11/yt-v")["completed"] = False
    code, out, _ = run(["verify", "--key", "ep42/clip11", "--apply"], fake, episodes, tmp_path, apply=True)
    assert code == 1 and "ep42/clip11/yt-v: not complete" in out
    assert _task(fake, "ep42/clip11")["completed"] is False


def test_record_url_cli_no_complete_and_note(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    code, out, _ = run(["record-url", "--key", "ep42/clip11/yt-v", "--url", "https://www.youtube.com/watch?v=AAAAAAAAAAA",
                        "--no-complete", "--note", "Scheduled: 2026-12-28T09:00:00-05:00", "--apply"],
                       fake, episodes, tmp_path, apply=True)
    sub = _task(fake, "ep42/clip11/yt-v")
    assert code == 0 and sub["completed"] is False and "Scheduled: 2026-12-28T09:00:00-05:00" in sub["notes"]


def test_a_v_only_clip_with_a_youtube_subtask_but_no_yt_verify_cannot_be_verified(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for slug in ("yt-h", "li-co-h", "yt-verify"):       # V-only template: no legacy subtasks
        del fake.tasks[_task(fake, f"ep42/clip12/{slug}")["gid"]]
    complete_clip(fake, 12)
    code, out, _ = run(["verify", "--key", "ep42/clip12"], fake, episodes, tmp_path)
    assert code == 1 and "ep42/clip12/yt-verify: subtask missing (run apply)" in out


# ---- review round 2: notes are validated, Scheduled replaces, both YouTube subtasks, no additions to Posted -------------

URL_YT = "https://www.youtube.com/watch?v=AAAAAAAAAAA"


@pytest.mark.parametrize("note", [
    "Scheduled: 2026-12-28T09:00", "Scheduled: tomorrow", "Scheduled: 2026-12-28T09:00:00-05:00\nURL: https://x.example/y",
    "Scheduled: 2026-12-28T09:00:00-05:00 [sib-key: ep1/clip1]", "URL: https://evil.example/x", "Evidence: ok",
    "ALERT: x", "line one\nline two", "see [sib-key: ep42/clip11]", "<sib-manifest v1>", "=== POSTING INFO"])
def test_record_url_refuses_a_note_that_is_not_one_plain_line(fake, episodes, tmp_path, note):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    client, remote = _remote(fake, tmp_path)
    n = len(fake.writes())
    with pytest.raises(at.TrackingError):
        at.record_url(client, remote, "ep42/clip11/yt-v", URL_YT, apply=True, complete=False, note=note)
    assert len(fake.writes()) == n


def test_a_new_scheduled_note_replaces_the_old_scheduled_line(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for when in ("2026-12-28T09:00:00-05:00", "2026-12-29T09:00:00-05:00", "2026-12-29T09:00:00-05:00"):
        client, remote = _remote(fake, tmp_path)
        at.record_url(client, remote, "ep42/clip11/yt-v", URL_YT, apply=True, complete=False, note=f"Scheduled: {when}")
    lines = _task(fake, "ep42/clip11/yt-v")["notes"].splitlines()
    assert [ln for ln in lines if ln.startswith("Scheduled:")] == ["Scheduled: 2026-12-29T09:00:00-05:00"]


def test_apply_adds_yt_h_and_yt_verify_under_an_approved_parent_that_has_only_yt_v(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip14")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    for slug in ("yt-h", "yt-verify"):
        del fake.tasks[_task(fake, f"ep42/clip14/{slug}")["gid"]]
    mark = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert [p.rsplit("/", 2)[-1] for m, p, _ in fake.writes()[mark:]] == ["subtasks", "subtasks"]
    assert {"ep42/clip14/yt-h", "ep42/clip14/yt-verify"} <= {at.marker_key(t["notes"]) for t in fake.tasks.values()}


def test_a_completed_or_posted_parent_gets_no_new_subtask(fake, episodes, tmp_path):
    """Why: Posted/completed means done; adding an open yt-verify to it would reopen finished work."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for n, how in ((15, "completed"), (16, "posted")):
        gids, parent = _family_gids(fake, f"ep42/clip{n}")
        if how == "completed":
            parent["completed"] = True
        else:
            parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Posted")}
        del fake.tasks[_task(fake, f"ep42/clip{n}/yt-verify")["gid"]]
    mark = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert not any(p.endswith("/subtasks") for _, p, _ in fake.writes()[mark:])


def test_verify_wants_both_youtube_subtasks_when_the_clip_has_any(fake, episodes, tmp_path):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for slug in ("yt-h", "li-co-h"):
        del fake.tasks[_task(fake, f"ep42/clip12/{slug}")["gid"]]
    complete_clip(fake, 12)
    code, out, _ = run(["verify", "--key", "ep42/clip12"], fake, episodes, tmp_path)
    assert code == 1 and "ep42/clip12/yt-h: subtask missing (run apply)" in out


@pytest.mark.parametrize("sep", ["\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_check_note_rejects_every_line_separator_str_splitlines_knows(sep):
    """Why: Asana (and str.splitlines) treat all of these as line breaks; one smuggled into a note could start a
    forged URL: or Evidence: line."""
    with pytest.raises(at.TrackingError):
        at.check_note(f"Scheduled: 2026-12-28T09:00:00-05:00{sep}URL: https://evil.example/x")
    with pytest.raises(at.TrackingError):
        at.check_note(f"plain note{sep}")
    with pytest.raises(at.TrackingError):
        at.check_note(f"plain{sep}note")


def _posted_historical_clip(fake, episodes, tmp_path, how, legacy=False):
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    gids, parent = _family_gids(fake, "ep42/clip17")
    complete_clip(fake, 17)
    for slug in (("yt-h", "yt-verify") if legacy else ("yt-h", "yt-verify", "li-co-h")):   # posted before yt-h / yt-verify
        del fake.tasks[_task(fake, f"ep42/clip17/{slug}")["gid"]]
    if how == "completed":
        parent["completed"] = True
    else:
        parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Posted")}
    return parent


@pytest.mark.parametrize("how", ["completed", "posted"])
@pytest.mark.parametrize("legacy", [False, True])
def test_verify_does_not_hold_a_posted_historical_clip_to_the_yt_h_yt_verify_rule(fake, episodes, tmp_path, how, legacy):
    from scripts.podcast_lib import asana_tracking as _at
    _posted_historical_clip(fake, episodes, tmp_path, how, legacy)
    client, remote = _remote(fake, tmp_path)
    assert _at.verify_problems(remote, "ep42/clip17") == []


def test_verify_still_holds_a_not_yet_posted_clip_to_the_rule(fake, episodes, tmp_path):
    _posted_historical_clip(fake, episodes, tmp_path, "posted")
    parent = _task(fake, "ep42/clip17")
    parent["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    parent["completed"] = False
    client, remote = _remote(fake, tmp_path)
    problems = at.verify_problems(remote, "ep42/clip17")
    assert any("yt-h: subtask missing" in p for p in problems) and any("yt-verify: subtask missing" in p for p in problems)


@pytest.mark.parametrize("how", ["completed", "posted"])
def test_apply_does_not_mutate_a_posted_historical_clip(fake, episodes, tmp_path, how):
    _posted_historical_clip(fake, episodes, tmp_path, how)
    mark = len(fake.writes())
    assert run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)[0] == 0
    assert not any("clip17" in str(b) or p.endswith("/subtasks") and "ep42/clip17" in str(b)
                   for _, p, b in fake.writes()[mark:] if b)


# ---- apply --only-missing-subtasks: add yt-h / yt-verify to existing parents and nothing else -------------------

import copy


def _only(fake, tmp_path, *extra, apply=False, slugs="yt-h,yt-verify"):
    client = AsanaClient(TOKEN, writes_enabled=apply, transport=fake.transport(),
                         log_path=tmp_path / "sib-asana" / "w2.jsonl", sleep=lambda s: None)
    out, err = io.StringIO(), io.StringIO()
    import contextlib
    argv = ["apply", "--only-missing-subtasks", slugs, *extra] + (["--apply"] if apply else [])
    with contextlib.redirect_stderr(err):
        code = at.main(argv, client=client, today=TODAY, out=out)
    client.close()
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def old_tree(fake, episodes, tmp_path):
    """Episode 42 clips 11-20 as tracked before yt-h / yt-verify existed; clip 14 Scheduled, 15 Posted,
    16 completed, 17 has no YouTube subtask at all, the rest still in Needs approval."""
    run(["apply", "--apply"], fake, episodes, tmp_path, apply=True)
    for n in range(11, 21):
        for slug in ("yt-h", "yt-verify"):
            del fake.tasks[_task(fake, f"ep42/clip{n}/{slug}")["gid"]]
    _task(fake, "ep42/clip14")["memberships"][0]["section"] = {"gid": _section_gid(fake, "Scheduled")}
    _task(fake, "ep42/clip15")["memberships"][0]["section"] = {"gid": _section_gid(fake, "Posted")}
    _task(fake, "ep42/clip16")["completed"] = True
    del fake.tasks[_task(fake, "ep42/clip17/yt-v")["gid"]]
    _task(fake, "ep42/clip12/yt-v")["due_at"] = "2027-02-01T14:00:00.000Z"   # a sibling date that differs from its parent's
    return fake


CREATING = [11, 12, 13, 14, 18, 19, 20]


def test_only_missing_dry_run_lists_every_create_by_key_and_parent_and_writes_nothing(old_tree, tmp_path):
    mark = len(old_tree.writes())
    code, out, _ = _only(old_tree, tmp_path)
    assert code == 0 and len(old_tree.writes()) == mark, "a dry run must not write (a mutation that writes fails here)"
    for n in CREATING:
        for slug in ("yt-h", "yt-verify"):
            assert f"CREATE ep42/clip{n}/{slug} under ep42/clip{n}" in out
    assert out.count("CREATE ") == 14 and "DRY RUN" in out


def test_only_missing_apply_creates_just_those_subtasks_and_changes_nothing_that_exists(old_tree, tmp_path):
    """Why: the owner wants the gap filled without touching one existing date, note, section or platform."""
    before = copy.deepcopy(old_tree.tasks)
    code, out, _ = _only(old_tree, tmp_path, apply=True)
    assert code == 0
    new = {g: t for g, t in old_tree.tasks.items() if g not in before}
    assert len(new) == 14
    for g, t in before.items():
        assert old_tree.tasks[g] == t, f"existing task {t['name']!r} was modified"
    assert all(m == "POST" and p.endswith("/subtasks") for m, p, _ in old_tree.writes()[-14:])
    for t in new.values():
        assert at.marker_key(t["notes"]).rsplit("/", 1)[1] in ("yt-h", "yt-verify")


def test_only_missing_uses_the_templates_and_the_yt_v_sibling_due_date_never_a_new_one(old_tree, tmp_path):
    _only(old_tree, tmp_path, apply=True)
    h12, v12 = _task(old_tree, "ep42/clip12/yt-h"), _task(old_tree, "ep42/clip12/yt-verify")
    assert h12["name"] == "Schedule horizontal YouTube video for E42 clip 12"
    assert v12["name"] == "Verify YouTube clip for E42 clip 12 is public"
    assert "--orientation H" in h12["notes"] and "verify-public" in v12["notes"]
    assert h12["due_at"] == v12["due_at"] == "2027-02-01T14:00:00.000Z" != _task(old_tree, "ep42/clip12")["due_at"]
    # no yt-v sibling date: the parent's
    _task(old_tree, "ep42/clip13/yt-v")["due_at"] = None
    del old_tree.tasks[_task(old_tree, "ep42/clip13/yt-h")["gid"]]
    _only(old_tree, tmp_path, apply=True)
    assert _task(old_tree, "ep42/clip13/yt-h")["due_at"] == _task(old_tree, "ep42/clip13")["due_at"]


def test_only_missing_never_gives_a_posted_completed_or_youtube_less_parent_anything(old_tree, tmp_path):
    _, out, _ = _only(old_tree, tmp_path, apply=True)
    for n in (15, 16, 17):
        assert not [t for t in old_tree.tasks.values() if (at.marker_key(t["notes"]) or "").startswith(f"ep42/clip{n}/yt-h")]
        assert not [t for t in old_tree.tasks.values() if (at.marker_key(t["notes"]) or "") == f"ep42/clip{n}/yt-verify"]
    assert "ep42/clip15: skipped (Posted)" in out and "ep42/clip16: skipped (completed)" in out
    assert "ep42/clip17: skipped (no YouTube subtask)" in out


def test_only_missing_creates_yt_h_before_yt_verify_so_yt_verify_is_last(old_tree, tmp_path):
    _only(old_tree, tmp_path, apply=True)
    order = [t["gid"] for t in old_tree.tasks.values() if t["parent"] == _task(old_tree, "ep42/clip14")["gid"]]
    keys = [at.marker_key(old_tree.tasks[g]["notes"]).rsplit("/", 1)[1] for g in order]
    assert keys[-2:] == ["yt-h", "yt-verify"] and keys.count("yt-verify") == 1


def test_only_missing_is_idempotent(old_tree, tmp_path):
    _only(old_tree, tmp_path, apply=True)
    mark = len(old_tree.writes())
    code, out, _ = _only(old_tree, tmp_path, apply=True)
    assert code == 0 and len(old_tree.writes()) == mark and "CREATE " not in out and "Nothing to create" in out


def test_only_missing_does_not_recreate_a_subtask_that_exists_even_completed(old_tree, tmp_path):
    _only(old_tree, tmp_path, apply=True, slugs="yt-h")
    _task(old_tree, "ep42/clip14/yt-h")["completed"] = True
    mark = len(old_tree.writes())
    _only(old_tree, tmp_path, apply=True, slugs="yt-h")
    assert len(old_tree.writes()) == mark


def test_only_missing_with_one_slug_creates_only_that_one(old_tree, tmp_path):
    _only(old_tree, tmp_path, apply=True, slugs="yt-verify")
    assert not [t for t in old_tree.tasks.values() if (at.marker_key(t["notes"]) or "").endswith("/yt-h")]
    assert _task(old_tree, "ep42/clip14/yt-verify")


@pytest.mark.parametrize("slugs", ["li-co-h", "x-v", "verify", "yt-h,drive", "", "ep42/clip14/yt-h", "yt-h,,yt-verify"])
def test_only_missing_refuses_any_key_outside_the_allowlist_before_any_read_or_write(old_tree, tmp_path, slugs):
    n = len(old_tree.requests)
    code, _, err = _only(old_tree, tmp_path, apply=True, slugs=slugs)
    assert code == 1 and "yt-h" in err and "yt-verify" in err
    assert len(old_tree.requests) == n


@pytest.fixture
def older_tree(old_tree, tmp_path):
    """Parents as the E29-E44 ones are: yt-h and yt-verify were added later, but there never was a yt-v subtask."""
    _only(old_tree, tmp_path, apply=True)
    for n in range(11, 21):
        gid = _task(old_tree, f"ep42/clip{n}/yt-v")["gid"] if _has(old_tree, f"ep42/clip{n}/yt-v") else None
        if gid:
            del old_tree.tasks[gid]
    return old_tree


def _has(fake, key: str) -> bool:
    return any(at.marker_key(t["notes"]) == key for t in fake.tasks.values())


def test_only_missing_creates_yt_v_where_the_parent_has_none(older_tree, tmp_path):
    """Why: the 25 backlog Shorts (E29-E33) were scheduled in Studio but their parents have no yt-v subtask, so the
    video id and the Scheduled: line could not be recorded in Asana."""
    code, out, _ = _only(older_tree, tmp_path, "--episode", "42", apply=True, slugs="yt-v")
    assert code == 0
    for n in CREATING + [17]:   # 17 has no YouTube subtask at all: yt-v IS the first one (E29-E33 parents are like it)
        v = _task(older_tree, f"ep42/clip{n}/yt-v")
        assert v["name"] == f"Schedule vertical YouTube video for E42 clip {n} (Short if 3 min or under)"
        assert v["due_at"] == _task(older_tree, f"ep42/clip{n}")["due_at"]   # no sibling: the parent's date
        assert at.marker_key(v["notes"]) == f"ep42/clip{n}/yt-v"
    for n in (15, 16):   # Posted and completed parents are history
        assert not _has(older_tree, f"ep42/clip{n}/yt-v")


def test_only_missing_yt_h_and_yt_verify_still_skip_a_parent_with_no_youtube_subtask(older_tree, tmp_path):
    """Why: only yt-v starts a clip's YouTube subtasks; the other two just complete a set that exists."""
    _, out, _ = _only(older_tree, tmp_path, "--episode", "42", apply=True, slugs="yt-h,yt-verify")
    assert "ep42/clip17: skipped (no YouTube subtask)" in out and not _has(older_tree, "ep42/clip17/yt-h")


def test_only_missing_yt_v_needs_an_episode_so_it_can_never_sweep_every_parent(older_tree, tmp_path):
    n = len(older_tree.requests)
    code, _, err = _only(older_tree, tmp_path, apply=True, slugs="yt-v")
    assert code == 1 and "--episode" in err
    assert len(older_tree.requests) == n


def test_only_missing_yt_v_is_idempotent_and_touches_nothing_existing(older_tree, tmp_path):
    before = copy.deepcopy(older_tree.tasks)
    _only(older_tree, tmp_path, "--episode", "42", apply=True, slugs="yt-v")
    created = [g for g in older_tree.tasks if g not in before]
    assert len(created) == len(CREATING) + 1 and all(older_tree.tasks[g] == before[g] for g in before)
    mark = len(older_tree.writes())
    code, out, _ = _only(older_tree, tmp_path, "--episode", "42", apply=True, slugs="yt-v")
    assert code == 0 and len(older_tree.writes()) == mark and "Nothing to create" in out


def test_only_missing_creates_yt_v_before_yt_verify_in_one_run(older_tree, tmp_path):
    """Why: yt-verify must stay the last subtask of a clip, and it is appended, so yt-v has to be created first."""
    del older_tree.tasks[_task(older_tree, "ep42/clip14/yt-verify")["gid"]]
    _only(older_tree, tmp_path, "--episode", "42", "--clips", "14-14", apply=True, slugs="yt-verify,yt-v")
    order = [t["gid"] for t in older_tree.tasks.values() if t["parent"] == _task(older_tree, "ep42/clip14")["gid"]]
    keys = [at.marker_key(older_tree.tasks[g]["notes"]).rsplit("/", 1)[1] for g in order]
    assert keys[-2:] == ["yt-v", "yt-verify"]


def test_only_missing_respects_the_episode_and_clips_filters(old_tree, tmp_path):
    _only(old_tree, tmp_path, "--episode", "42", "--clips", "12-13", apply=True)
    keys = {at.marker_key(t["notes"]) for t in old_tree.tasks.values()}
    assert {"ep42/clip12/yt-h", "ep42/clip13/yt-verify"} <= keys
    assert not ({"ep42/clip11/yt-h", "ep42/clip14/yt-verify", "ep42/clip20/yt-h"} & keys)
    code, _, err = _only(old_tree, tmp_path, "--clips", "12-13")
    assert code == 1 and "--clips needs --episode" in err
    mark = len(old_tree.writes())
    _only(old_tree, tmp_path, "--episode", "99", apply=True)
    assert len(old_tree.writes()) == mark


def test_only_missing_refuses_the_schedule_flags_that_apply_uses(old_tree, tmp_path):
    code, _, err = _only(old_tree, tmp_path, "--start", "2026-12-14")
    assert code == 1 and "--start" in err


def test_only_missing_never_touches_other_platform_or_release_tasks(old_tree, tmp_path):
    assert _task(old_tree, "ep46/release")      # the fixture tree carries the release tasks
    before = copy.deepcopy(old_tree.tasks)
    _only(old_tree, tmp_path, apply=True)
    assert [g for g in before if old_tree.tasks[g] != before[g]] == []
    assert not [t for g, t in old_tree.tasks.items() if g not in before and "/release" in at.marker_key(t["notes"])]
