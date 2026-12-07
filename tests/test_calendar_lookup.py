"""Read-only calendar lookup that PROPOSES recording dates for the owner to confirm.

Why: the recording date goes to YouTube Studio. A calendar entry is only evidence, so the module returns
ranked suggestions and nothing else; it must never write to the calendar, never leak attendees, links or
phone numbers, and a failed lookup must be reported, not hidden. All tests inject a fake runner: no gws,
no network, no real calendar.
"""
from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from scripts.podcast_lib import calendar_lookup as cl
from scripts.podcast_lib.calendar_lookup import CalendarLookupError, find_recording_candidates

POSTING = date(2026, 12, 8)
WRITE_VERBS = ("insert", "update", "delete", "patch", "move", "import", "quickAdd", "quickadd", "watch", "clear")


class FakeCalendar:
    """Returns `by_q[q]` for a search (None = the unfiltered listing); records every argv."""

    def __init__(self, by_q=None, fail=None, default=None):
        self.by_q = by_q or {}
        self.fail = fail or set()
        self.default = default if default is not None else []
        self.argvs: list[list[str]] = []

    def __call__(self, argv):
        self.argvs.append(list(argv))
        params = json.loads(argv[argv.index("--params") + 1])
        q = params.get("q")
        if q in self.fail or ("*" in self.fail):
            raise CalendarLookupError(f"gws calendar events list failed: boom for {q!r}")
        return {"items": self.by_q.get(q, self.default)}

    def queries(self):
        return {json.loads(a[a.index("--params") + 1]).get("q") for a in self.argvs}


def ev(title, start, *, status="confirmed", desc=None, all_day=False, **extra):
    e = {"summary": title, "status": status,
         "start": {"date": start} if all_day else {"dateTime": start},
         "end": {"date": start} if all_day else {"dateTime": start}}
    if desc is not None:
        e["description"] = desc
    e.update(extra)
    return e


def run(fake, **kw):
    args = dict(guest_name="Jenny White", company="Televerde", posting_date=POSTING, master_date=None, run=fake)
    args.update(kw)
    return find_recording_candidates(**args)


# ---- read-only argv -------------------------------------------------------------------------------

def test_runner_only_ever_sees_calendar_events_list_built_from_validated_values():
    fake = FakeCalendar(default=[ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")])
    run(fake)
    assert fake.argvs, "the lookup must query"
    for argv in fake.argvs:
        assert argv[:3] == ["calendar", "events", "list"] and argv[3] == "--params" and len(argv) == 5
        params = json.loads(argv[4])
        assert params["calendarId"] == "primary"
        assert set(params) <= {"calendarId", "timeMin", "timeMax", "q", "singleEvents", "orderBy", "maxResults", "fields"}
        assert not any(v.lower() in " ".join(argv).lower().split() for v in WRITE_VERBS)
        assert "auth" not in argv


def test_searches_the_agreed_terms_plus_the_unfiltered_window():
    fake = FakeCalendar()
    run(fake)
    assert fake.queries() == {"Software in Blue", "SIB", "Jenny White", "Televerde", None}


def test_query_text_with_control_characters_never_reaches_the_runner():
    fake = FakeCalendar()
    run(fake, guest_name="Jenny\n--evil White", company="")
    for argv in fake.argvs:
        q = json.loads(argv[4]).get("q")
        assert q is None or ("\n" not in q and q.isprintable())
    assert all(a[:3] == ["calendar", "events", "list"] for a in fake.argvs)


def test_the_requested_fields_exclude_attendees_links_and_locations():
    fake = FakeCalendar()
    run(fake)
    fields = json.loads(fake.argvs[0][4])["fields"]
    for banned in ("description", "attendees", "hangoutLink", "conferenceData", "location", "organizer", "creator", "htmlLink"):
        assert banned not in fields


def test_window_is_150_days_before_the_posting_date_to_the_posting_date():
    fake = FakeCalendar()
    res = run(fake)
    assert res.window == (date(2026, 7, 11), POSTING)
    p = json.loads(fake.argvs[0][4])
    assert p["timeMin"].startswith("2026-07-11T00:00:00") and p["timeMax"].startswith("2026-12-09T00:00:00")


def test_the_runner_refuses_anything_but_calendar_events_list(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    runner = cl.gws_runner(Path("/nonexistent-config"))
    for bad in (["auth", "login"], ["calendar", "events", "insert", "--params", "{}"],
                ["calendar", "events", "list", "--params", "{}", "--extra"], ["drive", "files", "list"]):
        with pytest.raises(CalendarLookupError):
            runner(bad)
    assert calls == [], "a refused argv must never reach gws"


def test_real_runner_runs_gws_in_a_temp_cwd_with_only_the_config_dir_env(monkeypatch, tmp_path):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout='{"items": []}', stderr="")

    monkeypatch.setattr(cl.subprocess, "run", fake_run)
    monkeypatch.setenv("SIB_CALENDAR_GWS_CONFIG", str(tmp_path / "cfg"))
    out = cl.gws_runner()(["calendar", "events", "list", "--params", "{}"])
    assert out == {"items": []}
    assert seen["argv"][0] == "gws" and seen["argv"][1:4] == ["calendar", "events", "list"]
    assert seen["env"]["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"] == str(tmp_path / "cfg")
    assert set(seen["env"]) == {"PATH", "HOME", "GOOGLE_WORKSPACE_CLI_CONFIG_DIR"}
    assert Path(seen["cwd"]) != Path.cwd() and "gws-" in str(seen["cwd"])
    assert seen["stdin"] == subprocess.DEVNULL


def test_default_config_dir_is_the_gmail_account(monkeypatch):
    monkeypatch.delenv("SIB_CALENDAR_GWS_CONFIG", raising=False)
    assert cl.config_dir() == Path("~/.config/gws-gmail-ctindel").expanduser()


def test_a_nonzero_gws_exit_is_an_error_with_redacted_text(monkeypatch):
    monkeypatch.setattr(cl.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, stdout="", stderr="auth failed API_TOKEN=abc123secret"))
    with pytest.raises(CalendarLookupError) as e:
        cl.gws_runner(Path("/x"))(["calendar", "events", "list", "--params", "{}"])
    assert "abc123secret" not in str(e.value)


def test_a_missing_gws_binary_is_an_error_not_a_crash(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("gws")
    monkeypatch.setattr(cl.subprocess, "run", boom)
    with pytest.raises(CalendarLookupError, match="cannot run gws"):
        cl.gws_runner(Path("/x"))(["calendar", "events", "list", "--params", "{}"])


# ---- candidates and ranking -----------------------------------------------------------------------

def test_no_match_gives_no_candidates_and_no_error():
    res = run(FakeCalendar(by_q={None: [ev("Dentist", "2026-11-20T10:00:00-05:00")]}))
    assert res.candidates == [] and res.error is None


def test_one_match_has_exactly_the_agreed_fields():
    res = run(FakeCalendar(by_q={"Jenny White": [ev("Recording w/ Jenny White", "2026-11-20T14:00:00-05:00")]}))
    assert len(res.candidates) == 1
    c = res.candidates[0]
    assert set(c) == {"date", "title", "start", "reason", "mentions_guest"}
    assert c["date"] == "2026-11-20" and c["start"] == "2026-11-20T14:00" and c["title"] == "Recording w/ Jenny White"
    assert c["mentions_guest"] is True and c["reason"]


def test_ranking_guest_first_then_title_match_then_proximity_to_the_master_file_date():
    items = [
        ev("Podcast recording", "2026-11-02T10:00:00-05:00"),                 # title match, far
        ev("Podcast recording", "2026-11-24T10:00:00-05:00"),                 # title match, near master
        ev("Lunch with Jenny White", "2026-10-01T12:00:00-04:00"),            # guest, far
        ev("Televerde sync", "2026-10-15T12:00:00-04:00"),                    # company, farther from master than guest
        ev("Weekly standup SIB", "2026-11-23T09:00:00-05:00"),
    ]
    res = run(FakeCalendar(by_q={None: items}), master_date=date(2026, 11, 25))
    got = [(c["date"], c["mentions_guest"]) for c in res.candidates]
    assert [g for _, g in got] == [True, True, False, False, False]
    assert [d for d, _ in got[:2]] == ["2026-10-15", "2026-10-01"], "within guest tier: nearer to master first"
    assert [d for d, _ in got[2:]] == ["2026-11-24", "2026-11-23", "2026-11-02"], "title tier: nearer to master first"


def test_an_event_found_by_several_queries_appears_once():
    e = ev("Software in Blue with Jenny White", "2026-11-20T14:00:00-05:00")
    res = run(FakeCalendar(default=[e]))
    assert len(res.candidates) == 1


def test_word_matching_does_not_fire_inside_other_words():
    res = run(FakeCalendar(by_q={None: [ev("Possible sibling visit", "2026-11-20T10:00:00-05:00")]}))
    assert res.candidates == []


def test_the_description_is_neither_requested_nor_used_for_matching():
    fake = FakeCalendar(by_q={None: [ev("Call", "2026-11-20T10:00:00-05:00",
                                        desc="Prep for Jenny White interview, dial +1 415 555 0100")]})
    res = run(fake)
    assert res.candidates == [], "matching is on the title only (a description can hold private notes)"
    assert "description" not in json.loads(fake.argvs[0][4])["fields"]


def test_a_search_hit_that_does_not_show_the_term_locally_is_kept_with_that_reason():
    res = run(FakeCalendar(by_q={"Jenny White": [ev("Intro call", "2026-11-20T10:00:00-05:00")]}))
    assert res.candidates[0]["mentions_guest"] is True
    assert "Jenny White" in res.candidates[0]["reason"]


def test_all_day_events_use_their_date_as_is():
    res = run(FakeCalendar(by_q={"SIB": [ev("SIB recording day", "2026-11-19", all_day=True)]}))
    assert res.candidates[0]["date"] == "2026-11-19" and res.candidates[0]["start"] == "2026-11-19"


@pytest.mark.parametrize("start,expected", [
    ("2026-11-21T02:30:00Z", "2026-11-20"),            # 21:30 EST the evening before
    ("2026-11-20T23:30:00-08:00", "2026-11-21"),       # 02:30 EST the next day (Pacific start)
    ("2026-11-20T19:30:00-05:00", "2026-11-20"),
    ("2026-07-21T02:30:00Z", "2026-07-20"),            # EDT, UTC-4
])
def test_the_date_is_the_new_york_calendar_date(start, expected):
    res = run(FakeCalendar(by_q={"SIB": [ev("SIB recording", start)]}))
    assert res.candidates[0]["date"] == expected


def test_cancelled_events_are_never_proposed():
    res = run(FakeCalendar(by_q={"Jenny White": [ev("Recording w/ Jenny White", "2026-11-20T14:00:00-05:00", status="cancelled")]}))
    assert res.candidates == []


def test_events_outside_the_window_are_dropped_even_if_the_server_returned_them():
    res = run(FakeCalendar(by_q={"SIB": [ev("SIB recording", "2026-12-20T10:00:00-05:00"),
                                          ev("SIB recording", "2026-01-05T10:00:00-05:00")]}))
    assert res.candidates == []


def test_recurring_instances_are_capped_and_not_duplicated():
    inst = [ev("SIB weekly sync", f"2026-11-{d:02d}T10:00:00-05:00", recurringEventId="r1") for d in range(1, 29)]
    res = run(FakeCalendar(by_q={"SIB": inst}), master_date=date(2026, 11, 20))
    assert len(res.candidates) == cl.MAX_CANDIDATES
    assert len({c["date"] for c in res.candidates}) == len(res.candidates)
    assert res.candidates[0]["date"] == "2026-11-20", "closest instance to the master file first"


def test_an_event_without_a_usable_start_is_skipped():
    res = run(FakeCalendar(by_q={"SIB": [{"summary": "SIB recording", "status": "confirmed", "start": {}},
                                          {"summary": "SIB recording", "start": {"dateTime": "garbage"}}]}))
    assert res.candidates == []


# ---- privacy ------------------------------------------------------------------------------------------

def test_attendee_emails_links_phone_numbers_and_descriptions_never_appear_in_the_result():
    e = ev("Software in Blue: jenny.white@televerde.com / https://zoom.us/j/123456789 +1 (415) 555-0100",
           "2026-11-20T14:00:00-05:00",
           desc="Dial-in +1 415 555 0100 pin 998877 https://meet.google.com/abc-defg-hij secret agenda",
           attendees=[{"email": "jenny.white@televerde.com", "displayName": "Jenny White"}],
           hangoutLink="https://meet.google.com/abc-defg-hij",
           conferenceData={"entryPoints": [{"uri": "tel:+14155550100"}]},
           location="555 Market St", organizer={"email": "boss@example.com"})
    res = run(FakeCalendar(by_q={"SIB": [e]}))
    blob = json.dumps({"c": res.candidates, "e": res.error})
    for leak in ("jenny.white@televerde.com", "zoom.us", "meet.google.com", "555", "998877", "secret agenda",
                 "boss@example.com", "555 Market", "tel:"):
        assert leak not in blob, leak
    assert set(res.candidates[0]) == {"date", "title", "start", "reason", "mentions_guest"}
    assert res.candidates[0]["date"] == "2026-11-20"


# ---- failure is loud but never blocks ---------------------------------------------------------------

def test_every_query_failing_reports_an_error_and_no_candidates():
    res = run(FakeCalendar(fail={"*"}))
    assert res.candidates == [] and res.error and "boom" in res.error


def test_one_failing_query_keeps_the_other_results_and_still_reports_the_error():
    res = run(FakeCalendar(by_q={"Jenny White": [ev("Recording w/ Jenny White", "2026-11-20T14:00:00-05:00")]},
                           fail={"Televerde"}))
    assert len(res.candidates) == 1 and res.error and "Televerde" in res.error


def test_error_text_is_redacted():
    def runner(argv):
        raise CalendarLookupError("failed with API_TOKEN=abc123secret")
    res = run(runner)
    assert "abc123secret" not in (res.error or "")


def test_an_unexpected_runner_exception_is_an_error_not_a_crash():
    def runner(argv):
        raise RuntimeError("weird")
    res = run(runner)
    assert res.candidates == [] and "weird" in res.error


def test_a_payload_that_is_not_a_mapping_is_an_error():
    res = run(lambda argv: ["not", "a", "mapping"])
    assert res.error and res.candidates == []


def test_no_guest_still_searches_the_show_terms():
    fake = FakeCalendar()
    run(fake, guest_name=None, company=None)
    assert fake.queries() == {"Software in Blue", "SIB", None}


def test_the_module_documents_the_credentials_deletion_risk():
    assert "credentials.enc" in cl.__doc__ and "Back up" in cl.__doc__


@pytest.mark.parametrize("raw,shown", [
    ("2026-11-20T14:00:00-05:00", "2026-11-20T14:00"),
    ("2026-11-21T02:30:45.123Z", "2026-11-20T21:30"),
    ("2026-07-21T02:30:00Z", "2026-07-20T22:30"),
])
def test_start_is_new_york_local_minute_precision_never_the_raw_timestamp(raw, shown):
    res = run(FakeCalendar(by_q={"SIB": [ev("SIB recording", raw)]}))
    assert res.candidates[0]["start"] == shown
    assert raw not in json.dumps(res.candidates)


# ---- F-4/F-12: any link, email or phone in a title is removed ---------------------------------------------

@pytest.mark.parametrize("title,gone", [
    ("SIB sync meet.google.com/abc-defg-hij", "meet.google.com"),
    ("SIB sync zoom.us/j/9876543210?pwd=abc", "zoom.us"),
    ("SIB sync zoom.us/j/9876543210?pwd=abc", "pwd=abc"),
    ("SIB sync us02web.zoom.us/j/123", "us02web"),
    ("SIB sync https://teams.microsoft.com/l/meetup-join/19%3ameeting", "teams.microsoft.com"),
    ("SIB sync teams.microsoft.com/l/meetup-join/x", "meetup-join"),
    ("SIB sync televerde.com/join", "televerde.com"),
    ("SIB sync bit.ly/3xYz", "bit.ly"),
    ("SIB sync jenny.white@televerde.com", "@televerde"),
    ("SIB sync call +1 (415) 555-0100", "555"),
    ("SIB sync dial 415-555-0100 pin 998877", "998877"),
    ("SIB sync www.example.org", "example.org"),
])
def test_titles_are_scrubbed_of_links_emails_and_numbers(title, gone):
    res = run(FakeCalendar(by_q={"SIB": [ev(title, "2026-11-20T14:00:00-05:00")]}))
    shown = res.candidates[0]["title"]
    assert gone not in shown and "SIB sync" in shown, shown


def test_scrubbing_keeps_person_and_company_names():
    res = run(FakeCalendar(by_q={"SIB": [ev("SIB recording with Jenny White of Televerde", "2026-11-20T14:00:00-05:00")]}))
    assert res.candidates[0]["title"] == "SIB recording with Jenny White of Televerde"


# ---- F-5/F-8: failure text never carries credentials, paths, home dir or emails ---------------------------

SECRET_TEXTS = [
    "token ya29.a0AfH6SMBxyz_abc-123",
    "client GOCSPX-abcdefghijklmnop",
    "refresh 1//0gAbCdEfGhIjKlMnOpQrStUv",
    "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
    "Authorization: Bearer abcDEF123456",
    "Bearer abcDEF123456",
    "cannot read /Users/ctindel/.config/gws-gmail-ctindel/credentials.enc",
    "cannot read ~/.config/gws-gmail-ctindel/token_cache.json",
    "failed for jenny.white@televerde.com",
]
LEAKS = ["ya29", "GOCSPX", "1//0g", "eyJhbGci", "abcDEF123456", "gws-gmail-ctindel", "credentials.enc",
         "token_cache", "jenny.white@", "/Users/ctindel"]


@pytest.mark.parametrize("text", SECRET_TEXTS)
def test_failure_text_is_scrubbed_in_the_result(text):
    def runner(argv):
        raise CalendarLookupError(f"gws calendar events list failed: {text}")
    res = run(runner)
    assert res.error and not any(leak in res.error for leak in LEAKS), res.error


@pytest.mark.parametrize("text", SECRET_TEXTS)
def test_the_real_runner_scrubs_stderr_before_it_becomes_an_error(monkeypatch, text):
    monkeypatch.setattr(cl.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, stdout="", stderr=text))
    with pytest.raises(CalendarLookupError) as e:
        cl.gws_runner(Path("/x"))(["calendar", "events", "list", "--params", "{}"])
    assert not any(leak in str(e.value) for leak in LEAKS), str(e.value)


def test_the_home_directory_and_config_paths_collapse(monkeypatch):
    monkeypatch.setenv("HOME", "/Users/someone")
    def runner(argv):
        raise CalendarLookupError("missing /Users/someone/.config/gws-x/credentials.enc and /Users/someone/other")
    res = run(runner)
    assert "/Users/someone" not in res.error and "<gws-config>" in res.error


def test_failure_text_is_length_capped():
    def runner(argv):
        raise CalendarLookupError("x" * 5000)
    assert len(run(runner).error) < 1200


# ---- round 2: config paths outside .config, cap after aggregation (F-8, F-19, F-23) -------------------------

def test_a_custom_config_dir_outside_dot_config_is_scrubbed(monkeypatch, tmp_path):
    cfg = tmp_path / "private" / "calendar-auth"
    monkeypatch.setenv("SIB_CALENDAR_GWS_CONFIG", str(cfg))
    def runner(argv):
        raise CalendarLookupError(f"gws failed: cannot decrypt {cfg}/credentials.enc")
    res = run(runner)
    assert str(cfg) not in res.error and "calendar-auth" not in res.error and "credentials.enc" not in res.error
    assert "<gws-config>" in res.error


def test_the_realpath_of_the_config_dir_is_scrubbed_too(monkeypatch, tmp_path):
    real = tmp_path / "real-cfg"
    real.mkdir()
    link = tmp_path / "link-cfg"
    link.symlink_to(real)
    monkeypatch.setenv("SIB_CALENDAR_GWS_CONFIG", str(link))
    def runner(argv):
        raise CalendarLookupError(f"gws failed: {real.resolve()}/token_cache.json")
    assert "real-cfg" not in run(runner).error


def test_the_real_runner_scrubs_an_explicit_config_dir_that_is_not_the_env_one(monkeypatch):
    monkeypatch.delenv("SIB_CALENDAR_GWS_CONFIG", raising=False)
    monkeypatch.setattr(cl.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, stdout="", stderr="bad /opt/secret-place/cfg/credentials.enc"))
    with pytest.raises(CalendarLookupError) as e:
        cl.gws_runner(Path("/opt/secret-place/cfg"))(["calendar", "events", "list", "--params", "{}"])
    assert "secret-place" not in str(e.value)


@pytest.mark.parametrize("path", ["/Users/anyone/work/x.json", "/private/var/folders/ab/cd/T/x", "/tmp/gws-1/download.html",
                                  "/home/anyone/.local/x", "/var/folders/zz/T/y"])
def test_absolute_paths_under_home_users_private_and_tmp_become_a_placeholder(path):
    def runner(argv):
        raise CalendarLookupError(f"gws wrote {path} and stopped")
    res = run(runner)
    assert path not in res.error and "anyone" not in res.error and "<path>" in res.error


def test_the_home_directory_is_scrubbed_wherever_it_is(monkeypatch):
    monkeypatch.setenv("HOME", "/srv/odd-home")
    def runner(argv):
        raise CalendarLookupError("gws wrote /srv/odd-home/stuff/y.json")
    assert "odd-home" not in run(runner).error


def test_the_total_failure_text_respects_the_cap_after_all_query_errors_are_joined():
    def runner(argv):
        raise CalendarLookupError("y" * 5000)
    res = run(runner)
    assert res.error and len(res.error) <= cl.MAX_ERROR_CHARS


def test_a_partial_failure_text_respects_the_cap_too():
    fake = FakeCalendar(fail={"SIB", "Televerde", "Jenny White"})
    res = run(fake)
    assert res.error and len(res.error) <= cl.MAX_ERROR_CHARS
