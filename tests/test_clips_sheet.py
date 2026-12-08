"""Clip-definition sheet parsing. Fixtures are the real Episode_46_clips rows."""
from __future__ import annotations

import json

import pytest

from scripts.podcast_lib import clips_sheet
from scripts.podcast_lib.clips_sheet import (
    ClipSheetError,
    parse_bounds,
    parse_clips_sheet,
    parse_timestamp,
)

EP46_VALUES = [
    ["Clip", "Timestamp in Main Video", "Starting / ending with", "", "Text Overlay"],
    ["1", "00:05:02",
     '"If you don\'t mind could you tell us..." up through 00:06:36 "Inside of the department of corrections for women for both locations"',
     "Introducing Televerde and the B2B business model operating with prison inmates"],
    ["2", "00:06:36",
     '"Are the customers of Televerde" up through 00:08:30 "we like to refer to as graduation dates"',
     "Customers like Televerde in big part because of the low turnover, which is abnormal for B2B SDR roles."],
    ["3", "00:08:31",
     '"I came across Televerde while I was serving a 12.5 year prison sentence"... up through 00:11:28 "that changed pretty quickly once I started"',
     "How Jenny got introduced to Televerde and why this job is so popular amongst inmates because its the highest paying role in prison",
     "Televerde graduates recidivism rate is 6% compared to 40-45% nationwide"],
    ["4", "00:14:31",
     '"I\'m just thinking about a typical manager relationship" up through 17:10 "but she smashes her quota every time because of that"',
     "How managers at Televerde coach the sales reps",
     "She smashes her quota every time"],
    ["7", "00:29:18",
     '"Now that you\'re out doing full time AE work". up through 31:50 "they want human SDR quality leads with AI prices, that\'s what I\'m running into"',
     "", "They want human SDR quality with AI prices"],
    ["9"], ["10"],
]


# ---- timestamps -----------------------------------------------------------

def test_parse_timestamp_hhmmss() -> None:
    assert parse_timestamp("00:05:02") == 302.0
    assert parse_timestamp("1:05:58") == 3958.0


def test_parse_timestamp_mmss_is_minutes_and_seconds() -> None:
    # The sheet writes end times like "17:10" meaning 17 min 10 s, not HH:MM.
    assert parse_timestamp("17:10") == 1030.0


@pytest.mark.parametrize("bad", ["", "abc", "1:2:3:4", "00:61:00", "12"])
def test_parse_timestamp_rejects_garbage(bad: str) -> None:
    with pytest.raises(ClipSheetError):
        parse_timestamp(bad)


# ---- start/end quote text -------------------------------------------------

def test_bounds_clip1_hhmmss_end() -> None:
    raw = ('"If you don\'t mind could you tell us..." up through 00:06:36 '
           '"Inside of the department of corrections for women for both locations"')
    start_q, end_ts, end_q = parse_bounds(raw)
    # The trailing ellipsis is decoration on the sheet, not part of the quote.
    assert start_q == "If you don't mind could you tell us"
    assert end_ts == "00:06:36"
    assert end_q == "Inside of the department of corrections for women for both locations"


def test_bounds_mmss_end_and_period_after_quote() -> None:
    raw = ('"Now that you\'re out doing full time AE work". up through 31:50 '
           '"they want human SDR quality leads with AI prices, that\'s what I\'m running into"')
    start_q, end_ts, end_q = parse_bounds(raw)
    assert start_q == "Now that you're out doing full time AE work"
    assert end_ts == "31:50"
    assert end_q.startswith("they want human SDR quality")


def test_bounds_without_end_quote_still_parses_timestamp() -> None:
    start_q, end_ts, end_q = parse_bounds('"Hello there" up through 00:01:00')
    assert (start_q, end_ts, end_q) == ("Hello there", "00:01:00", "")


def test_bounds_without_up_through_fails_loud() -> None:
    with pytest.raises(ClipSheetError):
        parse_bounds('"just a start quote"')


# ---- whole sheet ----------------------------------------------------------

def test_parse_ep46_sheet_skips_header_and_placeholders() -> None:
    clips = parse_clips_sheet(EP46_VALUES)
    assert [c.number for c in clips] == [1, 2, 3, 4, 7]


def test_parse_ep46_clip1_fields() -> None:
    c1 = parse_clips_sheet(EP46_VALUES)[0]
    assert c1.start_s == 302.0
    assert c1.end_s == 396.0  # 00:06:36
    assert c1.description.startswith("Introducing Televerde")
    assert c1.overlay == ""  # ragged row: only four populated columns


def test_parse_ep46_clip4_end_is_mmss() -> None:
    c4 = parse_clips_sheet(EP46_VALUES)[3]
    assert c4.start_s == 14 * 60 + 31
    assert c4.end_s == 17 * 60 + 10
    assert c4.overlay == "She smashes her quota every time"


def test_parse_ep46_clip3_has_overlay_in_column_e() -> None:
    c3 = parse_clips_sheet(EP46_VALUES)[2]
    assert c3.overlay == "Televerde graduates recidivism rate is 6% compared to 40-45% nationwide"


def test_empty_description_column_is_blank_not_overlay() -> None:
    c7 = parse_clips_sheet(EP46_VALUES)[4]
    assert c7.description == ""
    assert c7.overlay == "They want human SDR quality with AI prices"


def test_end_before_start_is_rejected() -> None:
    bad = [["1", "00:10:00", '"a" up through 00:05:00 "b"', "d", "o"]]
    with pytest.raises(ClipSheetError, match="end"):
        parse_clips_sheet(bad)


def test_non_numeric_clip_number_is_rejected() -> None:
    bad = [["Clip", "ts", "q"], ["x", "00:00:01", '"a" up through 00:00:05 "b"']]
    with pytest.raises(ClipSheetError):
        parse_clips_sheet(bad)


def test_duplicate_clip_numbers_are_rejected() -> None:
    row = ["1", "00:00:01", '"a" up through 00:00:05 "b"', "", ""]
    with pytest.raises(ClipSheetError, match="duplicate"):
        parse_clips_sheet([row, row])


def test_row_with_timestamp_but_no_quote_is_rejected() -> None:
    with pytest.raises(ClipSheetError):
        parse_clips_sheet([["3", "00:01:00"]])


def test_row_with_only_overlay_or_description_is_not_a_silent_placeholder() -> None:
    # Only a row whose B-E cells are all empty is a placeholder; text in D/E with
    # no timestamp is a half-filled clip and must fail loud.
    header = ["Clip", "Timestamp", "Starting / ending with", "", "Text Overlay"]
    with pytest.raises(ClipSheetError, match="clip 5"):
        parse_clips_sheet([header, ["5", "", "", "", "Overlay written but no bounds"]])


def test_unicode_digit_clip_number_is_rejected_not_crashing() -> None:
    # str.isdigit() accepts superscripts, which int() then refuses.
    header = ["Clip", "Timestamp", "Starting / ending with"]
    with pytest.raises(ClipSheetError, match="not an integer"):
        parse_clips_sheet([header, ["²", "00:00:01", '"a" up through 00:00:05 "b"']])


def test_up_through_is_preferred_when_the_start_quote_contains_through() -> None:
    raw = '"we went through" up through 00:06:36 "the end"'
    assert parse_bounds(raw) == ("we went through", "00:06:36", "the end")


def test_keyword_must_be_a_whole_word_inside_the_quote() -> None:
    # "tough" contains "to"; the end timestamp is still the one after "up through".
    raw = '"that was tough" up through 00:02:00 "done"'
    assert parse_bounds(raw) == ("that was tough", "00:02:00", "done")


def test_mmss_end_with_start_past_an_hour_is_minutes_and_seconds() -> None:
    # Start 1:05:00 (3900 s); the sheet's "67:10" end means 67 min 10 s (4030 s).
    row = ["1", "01:05:00", '"a" up through 67:10 "b"', "", ""]
    (clip,) = parse_clips_sheet([row])
    assert clip.start_s == 3900.0
    assert clip.end_s == 4030.0


def test_mmss_end_before_an_hour_long_start_fails_loud() -> None:
    # "05:10" read as MM:SS (310 s) is before the 1:05:00 start: reject, do not guess.
    row = ["1", "01:05:00", '"a" up through 05:10 "b"', "", ""]
    with pytest.raises(ClipSheetError, match="not after start"):
        parse_clips_sheet([row])


def test_gws_banner_skip_only_considers_line_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        returncode = 0
        stdout = 'note {not json here\n{"files": []}\n'
        stderr = ""

    monkeypatch.setattr(clips_sheet.subprocess, "run", lambda *a, **k: Proc())
    assert clips_sheet._gws_json(["drive", "files", "list"]) == {"files": []}


def test_gws_malformed_json_is_a_clip_sheet_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        returncode = 0
        stdout = '{"files": ['
        stderr = ""

    monkeypatch.setattr(clips_sheet.subprocess, "run", lambda *a, **k: Proc())
    with pytest.raises(ClipSheetError, match="malformed JSON"):
        clips_sheet._gws_json(["drive", "files", "list"])


def test_missing_gws_binary_is_a_clip_sheet_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "gws")

    monkeypatch.setattr(clips_sheet.subprocess, "run", boom)
    with pytest.raises(ClipSheetError, match="cannot run gws"):
        clips_sheet._gws_json(["drive", "files", "list"])


def test_gws_stderr_is_truncated_in_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        returncode = 1
        stdout = ""
        stderr = "E" * 5000

    monkeypatch.setattr(clips_sheet.subprocess, "run", lambda *a, **k: Proc())
    with pytest.raises(ClipSheetError) as info:
        clips_sheet._gws_json(["drive", "files", "list"])
    assert len(str(info.value)) < 600


def test_missing_folder_message_does_not_leak_the_drive_root_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips_sheet, "_gws_json", lambda args: {"files": []})
    with pytest.raises(ClipSheetError) as info:
        clips_sheet.find_clips_sheet_id(99)
    assert clips_sheet.SIB_DRIVE_ROOT_ID not in str(info.value)


def test_full_sheet_range_is_refused_as_possibly_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [["1", "00:00:01", '"a" up through 00:00:05 "b"']] * 50
    monkeypatch.setattr(clips_sheet, "_gws_json", lambda args: {"values": rows})
    with pytest.raises(ClipSheetError, match="truncated"):
        clips_sheet.fetch_clips_values("S46")


# ---- gws plumbing (no network: _gws_json is replaced) --------------------

def test_gws_json_skips_keyring_banner_line(monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        returncode = 0
        stdout = 'Using keyring backend: keyring\n{"files": []}\n'
        stderr = ""

    monkeypatch.setattr(clips_sheet.subprocess, "run", lambda *a, **k: Proc())
    assert clips_sheet._gws_json(["drive", "files", "list"]) == {"files": []}


def test_find_clips_sheet_id_walks_root_then_episode_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_gws(args: list[str]) -> dict:
        calls.append(args)
        if "1-sRbmHH6_S_fGJnATlMspUPs2OX9RaJR" in args[-1]:
            return {"files": [{"id": "F46", "name": "Episode_46", "mimeType": "application/vnd.google-apps.folder"},
                              {"id": "F45", "name": "Episode_45", "mimeType": "application/vnd.google-apps.folder"}]}
        return {"files": [{"id": "SHEET46", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.spreadsheet"}]}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    assert clips_sheet.find_clips_sheet_id(46) == "SHEET46"
    assert len(calls) == 2


def test_find_clips_sheet_id_missing_folder_fails_loud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips_sheet, "_gws_json", lambda args: {"files": []})
    with pytest.raises(ClipSheetError, match="Episode_99"):
        clips_sheet.find_clips_sheet_id(99)


def test_fetch_clips_sheet_end_to_end_with_fake_gws(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_gws(args: list[str]) -> dict:
        if args[0] == "drive":
            if "1-sRbmHH6" in args[-1]:
                return {"files": [{"id": "F46", "name": "Episode_46",
                                   "mimeType": "application/vnd.google-apps.folder"}]}
            return {"files": [{"id": "S46", "name": "Episode_46_clips",
                               "mimeType": "application/vnd.google-apps.spreadsheet"}]}
        return {"values": EP46_VALUES}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    clips = clips_sheet.fetch_clips_sheet(46)
    assert len(clips) == 5
    # Round-trips to the plain dict shape the YAML cache uses.
    json.dumps([c.as_dict() for c in clips])


# ---- round 2: folder/sheet lookup, header rule, gws JSON, truncation -------

def test_sheet_lookup_only_accepts_spreadsheets_and_asks_drive_for_them(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_gws(args: list[str]) -> dict:
        calls.append(args[-1])
        if "1-sRbmHH6" in args[-1]:
            return {"files": [{"id": "F46", "name": "Episode_46",
                               "mimeType": "application/vnd.google-apps.folder"}]}
        return {"files": [{"id": "DOC", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.document"},
                          {"id": "S46", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.spreadsheet"}]}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    assert clips_sheet.find_clips_sheet_id(46) == "S46"
    assert "application/vnd.google-apps.spreadsheet" in calls[-1]


def test_two_spreadsheets_with_the_clips_name_is_an_error_not_a_coin_toss(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_gws(args: list[str]) -> dict:
        if "1-sRbmHH6" in args[-1]:
            return {"files": [{"id": "F46", "name": "Episode_46",
                               "mimeType": "application/vnd.google-apps.folder"}]}
        return {"files": [{"id": "A", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.spreadsheet"},
                          {"id": "B", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.spreadsheet"}]}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    with pytest.raises(ClipSheetError, match="2 spreadsheets"):
        clips_sheet.find_clips_sheet_id(46)


def test_row_zero_is_a_header_only_when_column_b_is_not_a_timestamp() -> None:
    # A data row whose clip number is blank must fail, not vanish as a "header".
    with pytest.raises(ClipSheetError, match="not an integer"):
        parse_clips_sheet([["", "00:00:01", '"a" up through 00:00:05 "b"']])


def test_numbered_first_row_with_a_timestamp_is_data_not_header() -> None:
    (clip,) = parse_clips_sheet([["1", "00:00:01", '"a" up through 00:00:05 "b"']])
    assert clip.number == 1


def test_gws_skips_a_log_line_that_starts_with_a_brace(monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        returncode = 0
        stdout = '{warning: keyring locked\n{"files": []}\n'
        stderr = ""

    monkeypatch.setattr(clips_sheet.subprocess, "run", lambda *a, **k: Proc())
    assert clips_sheet._gws_json(["drive", "files", "list"]) == {"files": []}


def test_pre_numbered_template_of_50_rows_is_not_flagged_as_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[str(i)] for i in range(1, 51)]  # numbers in column A only
    monkeypatch.setattr(clips_sheet, "_gws_json", lambda args: {"values": rows})
    assert clips_sheet.fetch_clips_values("S46") == rows


def test_full_range_with_data_in_the_last_row_is_refused_as_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [["1", "00:00:01", '"a" up through 00:00:05 "b"']] * 49 + [["50", "00:01:00", '"c" up through 00:01:05 "d"']]
    monkeypatch.setattr(clips_sheet, "_gws_json", lambda args: {"values": rows})
    with pytest.raises(ClipSheetError, match="truncated"):
        clips_sheet.fetch_clips_values("S46")


# ---- round 3: header rule (A first), Drive paging --------------------------

def test_a_numbered_row_with_a_bad_timestamp_is_an_error_not_a_header() -> None:
    # Column A is a clip number, so the row is data, whatever B holds.
    with pytest.raises(ClipSheetError, match="clip 1|row 1"):
        parse_clips_sheet([["1", "not a time", '"a" up through 00:00:05 "b"']])


def test_a_text_first_row_is_a_header_even_when_column_b_is_not_a_timestamp() -> None:
    values = [["Clip", "Start", "Bounds"], ["1", "00:00:01", '"a" up through 00:00:05 "b"']]
    (clip,) = parse_clips_sheet(values)
    assert clip.number == 1


def test_drive_listing_follows_next_page_tokens_for_the_exact_count(monkeypatch: pytest.MonkeyPatch) -> None:
    import json as _json

    def fake_gws(args: list[str]) -> dict:
        params = _json.loads(args[-1])
        if "1-sRbmHH6" in params["q"]:
            return {"files": [{"id": "F46", "name": "Episode_46", "mimeType": "application/vnd.google-apps.folder"}]}
        if params.get("pageToken") == "p2":
            return {"files": [{"id": "S2", "name": "Episode_46_clips",
                               "mimeType": "application/vnd.google-apps.spreadsheet"}]}
        return {"files": [{"id": "S1", "name": "Episode_46_clips",
                           "mimeType": "application/vnd.google-apps.spreadsheet"}],
                "nextPageToken": "p2"}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    with pytest.raises(ClipSheetError, match="2 spreadsheets"):
        clips_sheet.find_clips_sheet_id(46)


def test_drive_listing_finds_a_sheet_on_the_second_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import json as _json

    def fake_gws(args: list[str]) -> dict:
        params = _json.loads(args[-1])
        if "1-sRbmHH6" in params["q"]:
            return {"files": [{"id": "F46", "name": "Episode_46", "mimeType": "application/vnd.google-apps.folder"}]}
        if params.get("pageToken") == "p2":
            return {"files": [{"id": "S2", "name": "Episode_46_clips",
                               "mimeType": "application/vnd.google-apps.spreadsheet"}]}
        return {"files": [], "nextPageToken": "p2"}

    monkeypatch.setattr(clips_sheet, "_gws_json", fake_gws)
    assert clips_sheet.find_clips_sheet_id(46) == "S2"


def test_gws_runs_with_stdin_closed_and_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from scripts.podcast_lib import clips_sheet
    seen: dict = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, stdout='{"files": []}', stderr="")

    monkeypatch.setattr(clips_sheet.subprocess, "run", fake_run)
    clips_sheet._gws_json(["drive", "files", "list"])
    # No prompt can wait on our stdin, and a hung CLI cannot block the pipeline forever.
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["timeout"] == 120


def test_gws_timeout_is_a_clip_sheet_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from scripts.podcast_lib import clips_sheet

    def hung(argv, **kw):
        raise subprocess.TimeoutExpired(cmd="gws", timeout=120)

    monkeypatch.setattr(clips_sheet.subprocess, "run", hung)
    with pytest.raises(clips_sheet.ClipSheetError, match="timed out"):
        clips_sheet._gws_json(["drive", "files", "list"])

