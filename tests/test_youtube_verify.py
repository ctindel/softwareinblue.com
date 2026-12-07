"""Pre-publish sanity check against the YouTube Data API (scripts/podcast_lib/youtube_verify.py).

Fakes only: an injected HTTP client answers videos.list, commentThreads.list and the thumbnail host.
Each test encodes a reason the owner would be hurt if the check lied: a wrong setting on a video about to be
published must FAIL, and anything the check could not read must never count as PASS.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

from scripts.podcast_lib import youtube_verify as yv

VID = "abcDEF12345"
CHANNEL = "UC8qfPUKO_rPmtvuB4nV87rg"
DESC = "How did a sales career start?\n\nSubscribe to us!"


def good_video() -> dict:
    return {
        "id": VID,
        "snippet": {
            "channelId": CHANNEL, "title": "Episode 46 | Jenny White", "description": DESC,
            "tags": ["sales", "presales"], "categoryId": "28", "defaultLanguage": "en",
            "defaultAudioLanguage": "en-US", "liveBroadcastContent": "none",
            "thumbnails": {"default": {"url": "https://i.ytimg.com/vi/x/default.jpg", "width": 120, "height": 90},
                           "maxres": {"url": "https://i.ytimg.com/vi/x/maxresdefault.jpg", "width": 1280, "height": 720}},
        },
        "status": {
            "uploadStatus": "processed", "privacyStatus": "private", "license": "youtube", "embeddable": True,
            "publicStatsViewable": True, "madeForKids": False, "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
        },
        "recordingDetails": {"recordingDate": "2026-11-20T00:00:00Z"},
        "contentDetails": {"duration": "PT1H0M8S", "definition": "hd", "contentRating": {}},
    }


def expected(**kw) -> yv.Expected:
    base = dict(
        title="Episode 46 | Jenny White", description=DESC, tags=("sales", "presales"),
        category="Science & Technology", language="en-US", recorded_on="2026-11-20", made_for_kids=False,
        age_restricted=False, altered_content=False, paid_promotion=False, license="youtube",
        allow_embedding=True, comments="off", visibility="private", publish_at=None, duration_s=3608,
        thumbnail=None, channel_id=CHANNEL,
    )
    base.update(kw)
    return yv.Expected(**base)


def gradient(invert: bool = False) -> bytes:
    img = Image.new("L", (160, 90))
    img.putdata([(255 - (x * 255 // 159)) if invert else (x * 255 // 159) for y in range(90) for x in range(160)])
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


class Fake:
    """Injected HTTP client. `calls` records (method, url, headers)."""

    def __init__(self, video=None, comments=(403, "commentsDisabled"), thumb=("ok", None), items=None):
        self.video = good_video() if video is None else video
        self.items = items
        self.comments = comments
        self.thumb = thumb
        self.calls: list[tuple] = []
        self.thumb_bytes = gradient()

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, dict(headers or {})))
        u = urlsplit(url)
        if u.path.endswith("/youtube/v3/videos"):
            items = [self.video] if self.items is None else self.items
            return yv.HttpResponse(200, json.dumps({"items": items}).encode())
        if u.path.endswith("/youtube/v3/commentThreads"):
            status, reason = self.comments
            if status == 200:
                return yv.HttpResponse(200, json.dumps({"items": [{"id": "c"}] if reason else []}).encode())
            return yv.HttpResponse(status, json.dumps({"error": {"errors": [{"reason": reason}], "message": reason}}).encode())
        if u.hostname == "i.ytimg.com":
            kind, _ = self.thumb
            if kind == "ok":
                return yv.HttpResponse(200, self.thumb_bytes)
            if kind == "raise":
                raise OSError("network down")
            return yv.HttpResponse(404, b"")
        raise AssertionError(f"unexpected request {method} {url}")


@pytest.fixture
def local_thumb(tmp_path: Path) -> Path:
    p = tmp_path / "thumb.png"
    p.write_bytes(gradient())
    return p


def check(exp=None, fake=None, allow=()):
    fake = fake or Fake()
    report = yv.check_video(exp or expected(), VID, fake, "ACCESS-TOKEN-123456", allow_unchecked=allow)
    return report, {c.field: c for c in report.checks}, fake


def test_full_pass_is_ready_and_every_required_check_passes(local_thumb):
    report, by, _ = check(expected(thumbnail=local_thumb))
    assert report.ready, [(c.field, c.status, c.detail) for c in report.checks if c.status != "PASS"]
    for field in ("channel", "title", "description", "category", "language", "tags", "recording_date",
                  "made_for_kids", "age_restriction", "ai_disclosure", "paid_promotion", "license", "embeddable",
                  "public_stats", "privacy", "publish_at", "upload_status", "processing_errors", "duration",
                  "live_broadcast", "thumbnail", "comments"):
        assert by[field].status == "PASS", field


def set_(path, value):
    def m(v):
        node = v
        for k in path[:-1]:
            node = node.setdefault(k, {})
        node[path[-1]] = value
    return m


def drop(path):
    def m(v):
        node = v
        for k in path[:-1]:
            node = node[k]
        node.pop(path[-1], None)
    return m


MISMATCHES = [
    ("title", set_(("snippet", "title"), "Something else"), "Something else"),
    ("description", set_(("snippet", "description"), DESC + " extra"), "index"),
    ("category", set_(("snippet", "categoryId"), "22"), "People & Blogs"),
    ("language", set_(("snippet", "defaultLanguage"), "fr"), "fr"),
    ("language", set_(("snippet", "defaultAudioLanguage"), "de-DE"), "de-DE"),
    ("language", drop(("snippet", "defaultLanguage")), "not set"),
    ("tags", set_(("snippet", "tags"), ["sales"]), "presales"),
    ("recording_date", set_(("recordingDetails", "recordingDate"), "2026-11-21T00:00:00Z"), "2026-11-21"),
    ("recording_date", drop(("recordingDetails",)), "no recording date"),
    ("made_for_kids", set_(("status", "madeForKids"), True), "madeForKids"),
    ("made_for_kids", set_(("status", "selfDeclaredMadeForKids"), True), "selfDeclaredMadeForKids"),
    ("age_restriction", set_(("contentDetails", "contentRating"), {"ytRating": "ytAgeRestricted"}), "ytAgeRestricted"),
    ("ai_disclosure", set_(("status", "containsSyntheticMedia"), True), "True"),
    ("paid_promotion", set_(("status", "paidProductPlacementDetails"), {"hasPaidProductPlacement": True}), "True"),
    ("license", set_(("status", "license"), "creativeCommon"), "creativeCommon"),
    ("embeddable", set_(("status", "embeddable"), False), "False"),
    ("public_stats", set_(("status", "publicStatsViewable"), False), "False"),
    ("privacy", set_(("status", "privacyStatus"), "public"), "public"),
    ("publish_at", set_(("status", "publishAt"), "2026-12-08T15:00:00Z"), "2026-12-08"),
    ("upload_status", set_(("status", "uploadStatus"), "uploaded"), "uploaded"),
    ("processing_errors", set_(("status", "failureReason"), "codec"), "codec"),
    ("processing_errors", set_(("status", "rejectionReason"), "duplicate"), "duplicate"),
    ("duration", set_(("contentDetails", "duration"), "PT1H0M20S"), "PT1H0M20S"),
    ("live_broadcast", set_(("snippet", "liveBroadcastContent"), "upcoming"), "upcoming"),
    ("channel", set_(("snippet", "channelId"), "UCotherotherotherother00"), "UCother"),
]


@pytest.mark.parametrize("field,mutate,needle", MISMATCHES, ids=[f"{m[0]}-{i}" for i, m in enumerate(MISMATCHES)])
def test_each_mismatch_fails_with_a_clear_message_and_blocks_ready(field, mutate, needle):
    video = good_video()
    mutate(video)
    report, by, _ = check(fake=Fake(video=video))
    assert by[field].status == "FAIL", by[field]
    assert needle in by[field].detail + str(by[field].actual), by[field]
    assert not report.ready


def test_paid_promotion_absent_means_false():
    _, by, _ = check()
    assert by["paid_promotion"].status == "PASS"


def test_description_failure_names_the_first_differing_index_with_context():
    video = good_video()
    video["snippet"]["description"] = "How did a sales career begin?\n\nSubscribe to us!"
    _, by, _ = check(fake=Fake(video=video))
    assert by["description"].status == "FAIL"
    assert "index 23" in by["description"].detail
    assert "start" in by["description"].detail and "begin" in by["description"].detail


def test_title_and_description_compare_after_nfkc_and_whitespace_normalisation():
    video = good_video()
    video["snippet"]["title"] = "Episode 46  |  Jenny White"
    video["snippet"]["description"] = "How did a sales career start?  \r\n\r\nSubscribe to us!  \n"
    _, by, _ = check(fake=Fake(video=video))
    assert by["title"].status == "PASS" and by["description"].status == "PASS"


def test_description_paragraph_break_is_not_normalised_away():
    video = good_video()
    video["snippet"]["description"] = "How did a sales career start? Subscribe to us!"
    _, by, _ = check(fake=Fake(video=video))
    assert by["description"].status == "FAIL"


@pytest.mark.parametrize("want,have,ok", [
    ("en-US", "en", True),        # YouTube often stores only the primary tag
    ("en-US", "en-US", True),
    ("en-US", "EN_us", True),     # case and underscore are not differences
    ("en", "en-US", True),
    ("en-US", "en-GB", False),    # both carry a region and they differ: a real difference
    ("en-US", "fr", False),
    ("en-US", "eng", False),      # no fuzzy primary-subtag matching
    ("en-US", "", False),
])
def test_language_equivalence_rule(want, have, ok):
    assert yv.language_equivalent(want, have) is ok


def test_language_is_checked_on_both_fields_and_each_may_differ_by_region_only():
    video = good_video()
    video["snippet"]["defaultLanguage"] = "en"
    video["snippet"]["defaultAudioLanguage"] = "en"
    _, by, _ = check(fake=Fake(video=video))
    assert by["language"].status == "PASS"


@pytest.mark.parametrize("stamp,ok", [
    ("2026-11-20T00:00:00Z", True),
    ("2026-11-20T00:00:00.000Z", True),
    ("2026-11-20T23:30:00Z", True),     # same UTC date, whatever the time
    ("2026-11-19T00:00:00Z", False),    # one day early: no timezone slack
    ("2026-11-21T00:00:00Z", False),
    ("garbage", False),
])
def test_recording_date_compares_the_utc_date_exactly(stamp, ok):
    video = good_video()
    video["recordingDetails"]["recordingDate"] = stamp
    _, by, _ = check(fake=Fake(video=video))
    assert (by["recording_date"].status == "PASS") is ok
    if not ok:
        assert "2026-11-20" in by["recording_date"].detail  # shows both values


def test_unchecked_required_field_blocks_ready_unless_explicitly_allowed(local_thumb):
    report, by, _ = check(expected(recorded_on=None, thumbnail=local_thumb))
    assert by["recording_date"].status == "UNCHECKED"
    assert not report.ready
    report, by, _ = check(expected(recorded_on=None, thumbnail=local_thumb), allow=("recording_date",))
    assert by["recording_date"].status == "UNCHECKED"  # still shown loudly
    assert report.ready


def test_unreadable_flags_are_unchecked_not_pass():
    video = good_video()
    del video["status"]["selfDeclaredMadeForKids"]
    del video["status"]["containsSyntheticMedia"]
    report, by, _ = check(fake=Fake(video=video))
    assert by["made_for_kids"].status == "UNCHECKED"
    assert by["ai_disclosure"].status == "UNCHECKED"
    assert not report.ready


def test_definition_is_informational_and_never_blocks(local_thumb):
    video = good_video()
    video["contentDetails"]["definition"] = "sd"
    report, by, _ = check(expected(thumbnail=local_thumb), Fake(video=video))
    assert by["definition"].status == "FAIL" and not by["definition"].required
    assert report.ready


def test_duration_tolerance_is_three_seconds():
    for iso, ok in (("PT1H0M11S", True), ("PT1H0M5S", True), ("PT1H0M12S", False), ("PT1H0M4S", False)):
        video = good_video()
        video["contentDetails"]["duration"] = iso
        _, by, _ = check(fake=Fake(video=video))
        assert (by["duration"].status == "PASS") is ok, iso


def test_scheduled_publish_must_match_the_instant_not_the_text():
    exp = expected(publish_at="2026-12-08T10:00:00-05:00")
    video = good_video()
    video["status"]["publishAt"] = "2026-12-08T15:00:00Z"
    _, by, _ = check(exp, Fake(video=video))
    assert by["publish_at"].status == "PASS"
    video["status"]["publishAt"] = "2026-12-08T16:00:00Z"
    _, by, _ = check(exp, Fake(video=video))
    assert by["publish_at"].status == "FAIL"
    _, by, _ = check(exp, Fake(video=good_video()))  # expected a schedule, video has none
    assert by["publish_at"].status == "FAIL"


def test_expected_public_visibility_is_a_separate_expectation():
    video = good_video()
    video["status"]["privacyStatus"] = "public"
    _, by, _ = check(expected(visibility="public"), Fake(video=video))
    assert by["privacy"].status == "PASS"


# ---- comments ---------------------------------------------------------------------------------

def test_comments_off_passes_only_on_403_commentsDisabled():
    _, by, fake = check(fake=Fake(comments=(403, "commentsDisabled")))
    assert by["comments"].status == "PASS"
    url = [c[1] for c in fake.calls if "commentThreads" in c[1]][0]
    q = parse_qs(urlsplit(url).query)
    assert q["part"] == ["id"] and q["videoId"] == [VID] and q["maxResults"] == ["1"]


@pytest.mark.parametrize("comments", [(200, True), (200, False)])
def test_comments_on_when_expected_off_fails(comments):
    report, by, _ = check(fake=Fake(comments=comments))
    assert by["comments"].status == "FAIL"
    assert "on" in by["comments"].detail.lower()
    assert not report.ready


@pytest.mark.parametrize("comments", [(403, "forbidden"), (500, "backendError"), (401, "authError"), (404, "videoNotFound")])
def test_comments_other_errors_are_unchecked_loudly(comments):
    report, by, _ = check(fake=Fake(comments=comments))
    assert by["comments"].status == "UNCHECKED"
    assert str(comments[0]) in by["comments"].detail
    assert not report.ready


def test_comments_expected_on_fails_when_disabled_and_hold_is_unverifiable():
    _, by, _ = check(expected(comments="on"), Fake(comments=(403, "commentsDisabled")))
    assert by["comments"].status == "FAIL"
    _, by, _ = check(expected(comments="on"), Fake(comments=(200, True)))
    assert by["comments"].status == "PASS"
    _, by, _ = check(expected(comments="hold"), Fake(comments=(200, True)))
    assert by["comments"].status == "UNCHECKED"
    assert "hold" in by["comments"].detail.lower()


# ---- thumbnail --------------------------------------------------------------------------------

def test_thumbnail_uses_the_largest_thumbnail_url_and_sends_no_bearer_to_the_image_host(local_thumb):
    _, by, fake = check(expected(thumbnail=local_thumb))
    thumb_calls = [c for c in fake.calls if "ytimg" in c[1]]
    assert [c[1] for c in thumb_calls] == ["https://i.ytimg.com/vi/x/maxresdefault.jpg"]
    assert "Authorization" not in thumb_calls[0][2]


def test_thumbnail_hash_mismatch_fails(local_thumb):
    fake = Fake()
    fake.thumb_bytes = gradient(invert=True)
    report, by, _ = check(expected(thumbnail=local_thumb), fake)
    assert by["thumbnail"].status == "FAIL"
    assert "distance" in by["thumbnail"].detail
    assert not report.ready


def test_thumbnail_survives_recompression(local_thumb):
    fake = Fake()
    buf = io.BytesIO()
    Image.open(io.BytesIO(gradient())).convert("RGB").resize((1280, 720)).save(buf, "JPEG", quality=60)
    fake.thumb_bytes = buf.getvalue()
    _, by, _ = check(expected(thumbnail=local_thumb), fake)
    assert by["thumbnail"].status == "PASS", by["thumbnail"].detail


@pytest.mark.parametrize("thumb", [("404", None), ("raise", None)])
def test_thumbnail_unfetchable_is_unchecked_loudly_never_pass(local_thumb, thumb):
    report, by, _ = check(expected(thumbnail=local_thumb), Fake(thumb=thumb))
    assert by["thumbnail"].status == "UNCHECKED"
    assert "by eye" in by["thumbnail"].detail
    assert not report.ready


def test_thumbnail_local_file_missing_is_unchecked(tmp_path):
    _, by, _ = check(expected(thumbnail=tmp_path / "nope.png"))
    assert by["thumbnail"].status == "UNCHECKED"


def test_thumbnail_missing_from_snippet_is_unchecked(local_thumb):
    video = good_video()
    video["snippet"]["thumbnails"] = {}
    _, by, _ = check(expected(thumbnail=local_thumb), Fake(video=video))
    assert by["thumbnail"].status == "UNCHECKED"


# ---- other ------------------------------------------------------------------------------------

def test_unknown_video_id_raises_instead_of_reporting():
    with pytest.raises(yv.VerifyError, match="no video"):
        check(fake=Fake(items=[]))


def test_json_shape():
    report, _, _ = check()
    doc = report.to_json(episode="46", video_id=VID)
    assert set(doc) >= {"episode", "video_id", "ready", "checks", "ui_only"}
    assert doc["ready"] is False  # thumbnail not given: UNCHECKED
    one = doc["checks"][0]
    assert set(one) == {"field", "status", "required", "expected", "actual", "detail"}
    json.dumps(doc)


def test_ui_only_fields_are_listed_not_pretended():
    report, _, _ = check()
    names = " ".join(report.ui_only)
    for word in ("notify", "chapters", "places", "concepts", "Shorts remixing"):
        assert word in names


def test_category_names_map_to_ids():
    assert yv.CATEGORY_IDS["science & technology"] == "28"
    assert yv.CATEGORY_IDS["people & blogs"] == "22"
    assert yv.CATEGORY_IDS["education"] == "27"
