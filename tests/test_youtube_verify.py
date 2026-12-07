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


def check(exp=None, fake=None, allow=(), **kw):
    fake = fake or Fake()
    report = yv.check_video(exp or expected(), VID, fake, "ACCESS-TOKEN-123456", allow_unchecked=allow, **kw)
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
    ("paid_promotion", set_(("paidProductPlacementDetails", "hasPaidProductPlacement"), True), "True"),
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


# ---- F-9: paid placement is its own videos.list part --------------------------------------------------

def test_paid_placement_part_is_requested():
    _, _, fake = check()
    url = [c[1] for c in fake.calls if urlsplit(c[1]).path.endswith("/videos")][0]
    parts = parse_qs(urlsplit(url).query)["part"][0].split(",")
    assert "paidProductPlacementDetails" in parts


def test_paid_placement_true_at_top_level_fails_when_expected_false():
    video = good_video()
    video["paidProductPlacementDetails"] = {"hasPaidProductPlacement": True}
    report, by, _ = check(fake=Fake(video=video))
    assert by["paid_promotion"].status == "FAIL" and not report.ready


def test_paid_placement_false_at_top_level_passes_and_true_is_expected_when_declared():
    video = good_video()
    video["paidProductPlacementDetails"] = {"hasPaidProductPlacement": False}
    assert check(fake=Fake(video=video))[1]["paid_promotion"].status == "PASS"
    video["paidProductPlacementDetails"] = {"hasPaidProductPlacement": True}
    assert check(expected(paid_promotion=True), Fake(video=video))[1]["paid_promotion"].status == "PASS"


def test_paid_placement_key_absent_is_false_only_when_the_other_parts_came_back():
    _, by, _ = check()  # good_video has snippet, status and contentDetails but no paid key
    assert by["paid_promotion"].status == "PASS"
    partial = {"id": VID, "snippet": good_video()["snippet"]}  # status and contentDetails missing: cannot trust absence
    _, by, _ = check(fake=Fake(video=partial))
    assert by["paid_promotion"].status == "UNCHECKED"


def test_paid_placement_under_the_wrong_key_is_never_a_silent_pass():
    video = good_video()
    video["status"]["paidProductPlacementDetails"] = {"hasPaidProductPlacement": True}
    report, by, _ = check(fake=Fake(video=video))
    assert by["paid_promotion"].status == "UNCHECKED"
    assert "unexpected" in by["paid_promotion"].detail and not report.ready


def test_license_missing_is_unchecked_not_fail_or_pass():
    video = good_video()
    del video["status"]["license"]
    _, by, _ = check(fake=Fake(video=video))
    assert by["license"].status == "UNCHECKED"


# ---- F-10: thumbnail comparison ------------------------------------------------------------------------

def png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def flat(color) -> bytes:
    return png(Image.new("RGB", (160, 90), color))


def checker() -> bytes:
    img = Image.new("RGB", (160, 90))
    img.putdata([(255, 255, 255) if ((x // 20) + (y // 15)) % 2 else (0, 0, 0) for y in range(90) for x in range(160)])
    return png(img)


def cells(flipped_rows: int) -> bytes:
    """A 9x8 picture blown up to 160x90: every row falls left to right (all dHash bits 1), except the first
    `flipped_rows` rows, which rise (bits 0). Few pixels differ by little: the mean difference stays tiny while
    the horizontal dHash moves by 8 bits per flipped row."""
    img = Image.new("L", (9, 8))
    img.putdata([(152 + 6 * x) if y < flipped_rows else (200 - 6 * x) for y in range(8) for x in range(9)])
    return png(img.resize((160, 90), Image.NEAREST).convert("RGB"))


def thumb_check(tmp_path, local: bytes, remote: bytes, video=None):
    p = tmp_path / "local.png"
    p.write_bytes(local)
    fake = Fake(video=video)
    fake.thumb_bytes = remote
    return check(expected(thumbnail=p), fake)[1]["thumbnail"]


def test_identical_images_pass(tmp_path):
    assert thumb_check(tmp_path, checker(), checker()).status == "PASS"


@pytest.mark.parametrize("a,b", [
    ((255, 0, 0), (0, 0, 255)),      # flat red vs flat blue: both hash to zero in a horizontal dHash
    ((0, 0, 0), (255, 255, 255)),
])
def test_different_flat_images_fail(tmp_path, a, b):
    assert thumb_check(tmp_path, flat(a), flat(b)).status == "FAIL"


def test_the_same_flat_image_passes_after_jpeg(tmp_path):
    buf = io.BytesIO()
    Image.open(io.BytesIO(flat((200, 30, 30)))).resize((1280, 720)).save(buf, "JPEG", quality=60)
    assert thumb_check(tmp_path, flat((200, 30, 30)), buf.getvalue()).status == "PASS"


def test_flat_versus_gradient_fails(tmp_path):
    assert thumb_check(tmp_path, flat((128, 128, 128)), gradient()).status == "FAIL"
    assert thumb_check(tmp_path, gradient(), flat((128, 128, 128))).status == "FAIL"


def test_different_pictures_fail(tmp_path):
    assert thumb_check(tmp_path, checker(), gradient()).status == "FAIL"
    assert thumb_check(tmp_path, gradient(), gradient(invert=True)).status == "FAIL"


def test_dhash_distance_threshold_is_enforced_when_everything_else_is_close(tmp_path):
    assert thumb_check(tmp_path, cells(0), cells(0)).status == "PASS"
    bad = thumb_check(tmp_path, cells(0), cells(2))     # 16 bits differ, pixels still almost the same
    assert bad.status == "FAIL" and "dHash" in bad.detail


def rows(values) -> bytes:
    img = Image.new("L", (8, 9))
    img.putdata([values[y] for y in range(9) for x in range(8)])
    return png(img.resize((160, 90), Image.NEAREST).convert("RGB"))


def test_vertical_dhash_alone_can_reject(tmp_path):
    """Every column is identical, so the horizontal hash cannot see the change; two reversed row steps move the
    vertical hash by 16 bits while the pixels stay within 12 levels of each other."""
    falling = [200 - 6 * r for r in range(9)]
    wobble = [188, 194, 200] + falling[3:]
    r = thumb_check(tmp_path, rows(falling), rows(wobble))
    assert r.status == "FAIL" and "vertical 16" in r.detail and "horizontal 0" in r.detail


def test_vertical_order_matters_too(tmp_path):
    a = Image.new("L", (160, 90))
    a.putdata([int(255 * y / 89) for y in range(90) for x in range(160)])
    b = Image.new("L", (160, 90))
    b.putdata([255 - int(255 * y / 89) for y in range(90) for x in range(160)])
    assert thumb_check(tmp_path, png(a.convert("RGB")), png(b.convert("RGB"))).status == "FAIL"


def test_letterboxed_43_thumbnail_is_unchecked_never_pass(tmp_path):
    video = good_video()
    video["snippet"]["thumbnails"] = {"high": {"url": "https://i.ytimg.com/vi/x/hqdefault.jpg", "width": 480, "height": 360}}
    box = Image.new("RGB", (480, 360), (0, 0, 0))
    box.paste(Image.open(io.BytesIO(gradient())).resize((480, 270)), (0, 45))
    r = thumb_check(tmp_path, gradient(), png(box), video)
    assert r.status == "UNCHECKED" and "letterbox" in r.detail and "by eye" in r.detail


def test_undecodable_remote_image_is_unchecked(tmp_path):
    assert thumb_check(tmp_path, gradient(), b"not an image").status == "UNCHECKED"


# ---- F-1, F-2: response sanity -------------------------------------------------------------------------

def test_a_response_for_another_video_id_is_refused():
    video = good_video()
    video["id"] = "zzzzzzzzzzz"
    with pytest.raises(yv.VerifyError, match="zzzzzzzzzzz"):
        check(fake=Fake(video=video))


@pytest.mark.parametrize("items", [[None], ["x"], [[]], [{"id": VID, "snippet": []}], [{"id": VID, "snippet": {"thumbnails": ["a"]}}]])
def test_odd_response_shapes_are_a_clean_error_not_a_traceback(items):
    with pytest.raises(yv.VerifyError):
        check(fake=Fake(items=items))


def test_top_level_list_json_is_a_clean_error():
    class ListHttp:
        def __call__(self, method, url, headers, body=None):
            return yv.HttpResponse(200, b"[1,2]")
    with pytest.raises(yv.VerifyError):
        yv.check_video(expected(), VID, ListHttp(), "t")


# ---- F-5: recording date offsets; F-8: real booleans ---------------------------------------------------

@pytest.mark.parametrize("stamp,ok", [
    ("2026-11-20T23:30:00-05:00", False),   # that is 2026-11-21 04:30 UTC: the date part alone would wrongly pass
    ("2026-11-21T02:00:00+05:00", True),    # that is 2026-11-20 21:00 UTC: the date part alone would wrongly fail
])
def test_recording_date_converts_offsets_to_utc_before_comparing(stamp, ok):
    video = good_video()
    video["recordingDetails"]["recordingDate"] = stamp
    assert (check(fake=Fake(video=video))[1]["recording_date"].status == "PASS") is ok


@pytest.mark.parametrize("field,path", [("embeddable", ("status", "embeddable")), ("public_stats", ("status", "publicStatsViewable"))])
def test_integer_one_is_not_the_boolean_true(field, path):
    video = good_video()
    set_(path, 1)(video)
    assert check(fake=Fake(video=video))[1][field].status == "UNCHECKED"  # a number is not a boolean: unreadable


# ---- round 2 --------------------------------------------------------------------------------------------
# F-13: paidProductPlacementDetails must be absent, or a dict with a real boolean. Anything else cannot be
# read, and an unreadable required field blocks READY.

@pytest.mark.parametrize("bad", [
    [], [{"hasPaidProductPlacement": True}], "true", "", True, False, 1, 0, {}, {"hasPaidProductPlacement": None},
    {"hasPaidProductPlacement": "true"}, {"hasPaidProductPlacement": 1}, {"hasPaidProductPlacement": [True]},
    {"somethingElse": True}, None,
], ids=lambda b: repr(b)[:40])
def test_malformed_paid_placement_part_is_unchecked_and_blocks_ready(bad):
    video = good_video()
    video["paidProductPlacementDetails"] = bad
    report, by, _ = check(fake=Fake(video=video))
    assert by["paid_promotion"].status == "UNCHECKED", by["paid_promotion"]
    assert not report.ready


@pytest.mark.parametrize("where", ["status", "top"])
def test_flat_paid_flag_in_the_wrong_place_is_unchecked(where):
    video = good_video()
    (video["status"] if where == "status" else video)["hasPaidProductPlacement"] = True
    report, by, _ = check(fake=Fake(video=video))
    assert by["paid_promotion"].status == "UNCHECKED" and not report.ready


# F-14, F-18, F-19: the thumbnail comparison is pixel level. YouTube re-encodes the upload (JPEG, resized), so the
# same file differs by a few levels; a same-template thumbnail of another episode differs by whole blocks.

def template(text_dx=0, tone=(224, 172, 140), head_dx=0, extra_line=False) -> Image.Image:
    """SYNTHETIC stand-in for the d1 thumbnail (design/generated is gitignored, so the real file is not in the
    test environment): navy background, three white text blocks, a shaded photo-like head and shoulders. The real
    Episode 46 d1 PNG was measured by hand with the same functions; the numbers are in the PR trail."""
    from PIL import ImageDraw
    img = Image.new("RGB", (1920, 1080), (18, 28, 78))
    d = ImageDraw.Draw(img)
    for i, w in enumerate((900, 760, 840)):
        d.rectangle([80 + text_dx, 120 + i * 130, 80 + text_dx + w, 120 + i * 130 + 90], fill=(245, 245, 245))
    if extra_line:
        d.rectangle([80, 520, 700, 590], fill=(245, 245, 245))
    cx = 1400 + head_dx
    for r in range(380, 0, -4):
        k = r / 380
        d.ellipse([cx - r, 480 - r, cx + r, 480 + r], fill=tuple(int(c * (0.45 + 0.55 * (1 - k * 0.6))) for c in tone))
    d.rectangle([cx - 420, 800, cx + 420, 1080], fill=(60, 70, 110))
    return img


def jpeg(img: Image.Image, size, quality) -> bytes:
    buf = io.BytesIO()
    img.resize(size, Image.LANCZOS).save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def png_bytes(img: Image.Image) -> bytes:
    return png(img)


@pytest.mark.parametrize("size", [(1280, 720), (640, 360)])
@pytest.mark.parametrize("quality", [70, 80, 95])
def test_the_same_thumbnail_reencoded_by_youtube_passes(tmp_path, size, quality):
    base = template()
    r = thumb_check(tmp_path, png_bytes(base), jpeg(base, size, quality))
    assert r.status == "PASS", f"{size} q{quality}: {r.detail}"


@pytest.mark.parametrize("name,other", [
    ("text bars moved 100 px", dict(text_dx=100)),
    ("different face tone", dict(tone=(120, 80, 60))),
    ("extra text line", dict(extra_line=True)),
    ("head moved 80 px", dict(head_dx=80)),
])
def test_a_sibling_thumbnail_from_the_same_template_fails(tmp_path, name, other):
    r = thumb_check(tmp_path, png_bytes(template()), jpeg(template(**other), (1280, 720), 85))
    assert r.status == "FAIL", f"{name}: {r.detail}"


def checker_gray(a=109, b=147, cell=4) -> bytes:
    img = Image.new("RGB", (160, 90))
    img.putdata([(a,) * 3 if ((x // cell) + (y // cell)) % 2 else (b,) * 3 for y in range(90) for x in range(160)])
    return png(img)


def test_flat_gray_against_a_checkerboard_of_the_same_mean_fails_both_ways(tmp_path):
    assert thumb_check(tmp_path, flat((128, 128, 128)), checker_gray()).status == "FAIL"
    assert thumb_check(tmp_path, checker_gray(), flat((128, 128, 128))).status == "FAIL"


def test_the_same_checkerboard_passes(tmp_path):
    assert thumb_check(tmp_path, checker_gray(), checker_gray()).status == "PASS"


def test_no_subcheck_is_skipped_for_flat_images():
    flat_m = yv.thumbnail_metrics(Image.new("RGB", (160, 90), (128,) * 3), Image.new("RGB", (160, 90), (128,) * 3))
    assert set(flat_m) == {"gray", "chan", "block", "dh", "dv"}
    assert flat_m == {"gray": 0, "chan": 0, "block": 0, "dh": 0, "dv": 0}


BASE = {"gray": 0, "chan": 0, "block": 0, "dh": 0, "dv": 0}


@pytest.mark.parametrize("key,at_max,over,name", [
    ("gray", yv.THUMB_MAD_MAX, yv.THUMB_MAD_MAX + 0.01, "gray"),
    ("chan", yv.THUMB_CHAN_MAX, yv.THUMB_CHAN_MAX + 0.01, "channel"),
    ("block", yv.THUMB_BLOCK_MAX, yv.THUMB_BLOCK_MAX + 1, "block"),
    ("dh", yv.THUMB_HAMMING_MAX, yv.THUMB_HAMMING_MAX + 1, "dHash"),
    ("dv", yv.THUMB_HAMMING_MAX, yv.THUMB_HAMMING_MAX + 1, "dHash"),
])
def test_every_thumbnail_threshold_passes_at_the_maximum_and_fails_just_over(key, at_max, over, name):
    assert yv.thumbnail_failures({**BASE, key: at_max}) == []
    assert yv.thumbnail_failures({**BASE, key: over}) == [name]


def test_the_thresholds_are_the_documented_numbers():
    assert (yv.THUMB_MAD_MAX, yv.THUMB_CHAN_MAX, yv.THUMB_BLOCK_MAX, yv.THUMB_HAMMING_MAX) == (6, 8, 24, 6)


def cell_pic(n: int, transpose: bool) -> Image.Image:
    """A 9x8 (or 8x9) picture blown up to 16:9. n pixels are nudged so exactly n dHash bits flip in one direction
    while the pixels stay within 6 levels."""
    if not transpose:
        px = [[200 - 6 * x for x in range(9)] for _ in range(8)]
        for y in range(n):
            px[y][1] = 206
        img = Image.new("L", (9, 8))
        img.putdata([px[y][x] for y in range(8) for x in range(9)])
    else:
        px = [[200 - 6 * y for _ in range(8)] for y in range(9)]
        for x in range(n):
            px[1][x] = 206
        img = Image.new("L", (8, 9))
        img.putdata([px[y][x] for y in range(9) for x in range(8)])
    return img.resize((160, 90), Image.NEAREST).convert("RGB")


@pytest.mark.parametrize("transpose,field", [(False, "dh"), (True, "dv")])
def test_dhash_boundary_on_real_images_is_six_pass_seven_fail(tmp_path, transpose, field):
    at = yv.thumbnail_metrics(cell_pic(0, transpose), cell_pic(yv.THUMB_HAMMING_MAX, transpose))
    over = yv.thumbnail_metrics(cell_pic(0, transpose), cell_pic(yv.THUMB_HAMMING_MAX + 1, transpose))
    assert at[field] == yv.THUMB_HAMMING_MAX and yv.thumbnail_failures(at) == []
    assert over[field] == yv.THUMB_HAMMING_MAX + 1 and yv.thumbnail_failures(over) == ["dHash"]
    assert thumb_check(tmp_path, png_bytes(cell_pic(0, transpose)), png_bytes(cell_pic(6, transpose))).status == "PASS"
    assert thumb_check(tmp_path, png_bytes(cell_pic(0, transpose)), png_bytes(cell_pic(7, transpose))).status == "FAIL"


def with_bars(img: Image.Image, px: int) -> bytes:
    img = img.copy()
    for y in list(range(px)) + list(range(1080 - px, 1080)):
        for x in range(0, 1920, 1):
            img.putpixel((x, y), (0, 0, 0))
    return png(img.resize((640, 360), Image.LANCZOS))


def test_black_bars_baked_into_a_16_9_image_are_unchecked_beyond_five_percent(tmp_path):
    base = template()
    r = thumb_check(tmp_path, png_bytes(base), with_bars(base, 60))          # 5.6% top and bottom
    assert r.status == "UNCHECKED" and "bars" in r.detail and "by eye" in r.detail


def test_bars_up_to_five_percent_are_still_compared(tmp_path):
    base = template()
    r = thumb_check(tmp_path, png_bytes(base), with_bars(base, 54))          # exactly 5%: compared, not skipped
    assert r.status in ("PASS", "FAIL")


def test_bars_present_in_both_images_are_compared_normally(tmp_path):
    barred = with_bars(template(), 120)
    big = Image.open(io.BytesIO(barred)).resize((1920, 1080))
    assert thumb_check(tmp_path, png_bytes(big), barred).status == "PASS"


def test_an_all_black_picture_is_not_a_bar_case(tmp_path):
    assert thumb_check(tmp_path, flat((0, 0, 0)), flat((255, 255, 255))).status == "FAIL"


def test_a_passing_thumbnail_adds_the_confirm_by_eye_reminder(local_thumb):
    report, _, _ = check(expected(thumbnail=local_thumb))
    assert any("confirm the thumbnail by eye" in u for u in report.ui_only)
    assert any("confirm the thumbnail by eye" in u for u in report.to_json(episode=1, video_id=VID)["ui_only"])
    report, _, _ = check(expected(thumbnail=local_thumb), Fake(thumb=("404", None)))
    assert not any("confirm the thumbnail by eye" in u for u in report.ui_only)  # UNCHECKED already says by eye


def test_thumbnail_size_cap_is_enforced_at_the_byte(tmp_path, monkeypatch):
    data = gradient()
    local = tmp_path / "l.png"
    local.write_bytes(data)
    monkeypatch.setattr(yv, "MAX_THUMB_BYTES", len(data))
    assert check(expected(thumbnail=local))[1]["thumbnail"].status == "PASS"
    monkeypatch.setattr(yv, "MAX_THUMB_BYTES", len(data) - 1)
    assert check(expected(thumbnail=local))[1]["thumbnail"].status == "UNCHECKED"


# F-15, F-20: any field of the wrong type is a clean FAIL or UNCHECKED, never a traceback and never READY.

def test_string_thumbnail_dimensions_do_not_crash(local_thumb):
    video = good_video()
    video["snippet"]["thumbnails"] = {"a": {"url": "https://i.ytimg.com/vi/x/a.jpg", "width": "1280", "height": "720"},
                                      "b": {"url": "https://i.ytimg.com/vi/x/b.jpg", "width": None, "height": 5.5}}
    assert check(expected(thumbnail=local_thumb), Fake(video=video))[1]["thumbnail"].status in ("PASS", "UNCHECKED")


FUZZ = [("snippet", k) for k in ("channelId", "title", "description", "tags", "categoryId", "defaultLanguage",
                                 "defaultAudioLanguage", "liveBroadcastContent", "thumbnails")] + \
       [("status", k) for k in ("uploadStatus", "privacyStatus", "license", "embeddable", "publicStatsViewable",
                                "madeForKids", "selfDeclaredMadeForKids", "containsSyntheticMedia")] + \
       [("recordingDetails", "recordingDate"), ("contentDetails", "duration"), ("snippet", "tags")]
JUNK = [5, 1.5, True, False, [1], ["x"], [], {"a": 1}, {}, None, "zzz", ""]


@pytest.mark.parametrize("path", FUZZ, ids=lambda p: ".".join(p))
def test_a_wrong_type_in_any_checked_field_never_crashes_and_never_gives_ready(path, local_thumb):
    import copy
    for junk in JUNK:
        video = copy.deepcopy(good_video())
        original = video[path[0]][path[1]]
        if junk == original and type(junk) is type(original):
            continue
        video[path[0]][path[1]] = junk
        try:
            report = yv.check_video(expected(thumbnail=local_thumb), VID, Fake(video=video), "tok")
        except yv.VerifyError:
            continue  # refusing to judge is fine
        assert not report.ready, f"{'.'.join(path)}={junk!r} gave READY"


@pytest.mark.parametrize("junk", [5, "x", [1], True])
def test_content_rating_that_is_not_an_object_is_unchecked(junk):
    video = good_video()
    video["contentDetails"]["contentRating"] = junk
    report, by, _ = check(fake=Fake(video=video))
    assert by["age_restriction"].status == "UNCHECKED" and not report.ready


def test_non_text_title_and_tags_are_unchecked():
    video = good_video()
    video["snippet"]["title"] = 5
    video["snippet"]["tags"] = [1, 2]
    _, by, _ = check(fake=Fake(video=video))
    assert by["title"].status == "UNCHECKED" and "unexpected type" in by["title"].detail
    assert by["tags"].status == "UNCHECKED"


def test_a_43_image_without_bars_is_still_unchecked_for_its_shape(tmp_path):
    """The aspect rule stands on its own: a 4:3 picture is refused even when no black bars are detectable."""
    video = good_video()
    video["snippet"]["thumbnails"] = {"high": {"url": "https://i.ytimg.com/vi/x/hqdefault.jpg", "width": 480, "height": 360}}
    stretched = png(Image.open(io.BytesIO(gradient())).resize((480, 360)))
    r = thumb_check(tmp_path, gradient(), stretched, video)
    assert r.status == "UNCHECKED" and "not 16:9" in r.detail


def test_a_non_16_9_local_thumbnail_is_unchecked_too(tmp_path):
    odd = png(Image.open(io.BytesIO(gradient())).resize((100, 100)))
    r = thumb_check(tmp_path, odd, gradient())
    assert r.status == "UNCHECKED" and "local" in r.detail and "not 16:9" in r.detail


def test_a_one_level_step_is_not_structure_for_dhash(tmp_path):
    """A dHash bit needs a brightness step of more than THUMB_DHASH_MARGIN: one level of JPEG ripple must not read
    as structure, or a re-encoded flat picture would fail against itself."""
    ripple = Image.new("L", (9, 8))
    ripple.putdata([129 if x % 2 == 0 else 128 for y in range(8) for x in range(9)])
    big = ripple.resize((160, 90), Image.NEAREST).convert("RGB")
    r = thumb_check(tmp_path, flat((128, 128, 128)), png(big))
    assert r.status == "PASS", r.detail
    assert yv.thumbnail_metrics(Image.new("RGB", (160, 90), (128,) * 3), big)["dh"] == 0


# ---- round 3: every field is read type-strict before it is compared ----------------------------------------
# A wrong-typed value must never PASS: tags as an object whose keys match, a list for ytRating, a falsey
# failureReason. Absent (or JSON null) is the only "empty" that may pass, and only where absence means "no".

def test_tags_as_an_object_with_the_expected_keys_is_unchecked_not_pass():
    video = good_video()
    video["snippet"]["tags"] = {"sales": 1, "presales": 2}
    report, by, _ = check(fake=Fake(video=video))
    assert by["tags"].status == "UNCHECKED" and not report.ready


@pytest.mark.parametrize("tags", [["sales", 5], "sales,presales", 5, [["sales"], "presales"]])
def test_tags_must_be_a_list_of_text(tags):
    video = good_video()
    video["snippet"]["tags"] = tags
    assert check(fake=Fake(video=video))[1]["tags"].status == "UNCHECKED"


def test_absent_tags_mean_an_empty_list():
    video = good_video()
    del video["snippet"]["tags"]
    assert check(expected(tags=()), Fake(video=video))[1]["tags"].status == "PASS"
    assert check(expected(), Fake(video=video))[1]["tags"].status == "FAIL"


@pytest.mark.parametrize("rating", [["ytAgeRestricted"], 5, True, {"x": 1}, []])
def test_a_non_text_yt_rating_is_unchecked(rating):
    video = good_video()
    video["contentDetails"]["contentRating"] = {"ytRating": rating}
    report, by, _ = check(fake=Fake(video=video))
    assert by["age_restriction"].status == "UNCHECKED" and not report.ready


def test_age_restriction_needs_the_content_details_part():
    video = good_video()
    del video["contentDetails"]
    assert check(fake=Fake(video=video))[1]["age_restriction"].status == "UNCHECKED"


@pytest.mark.parametrize("reason", [0, {}, [], "", False, 5, ["x"], {"a": 1}])
@pytest.mark.parametrize("key", ["failureReason", "rejectionReason"])
def test_a_present_reason_that_is_not_non_empty_text_never_passes(key, reason):
    video = good_video()
    video["status"][key] = reason
    report, by, _ = check(fake=Fake(video=video))
    assert by["processing_errors"].status in ("FAIL", "UNCHECKED") and not report.ready


def test_a_text_reason_is_a_fail_and_a_null_reason_is_absent():
    video = good_video()
    video["status"]["failureReason"] = "codec"
    assert check(fake=Fake(video=video))[1]["processing_errors"].status == "FAIL"
    video["status"]["failureReason"] = None
    assert check(fake=Fake(video=video))[1]["processing_errors"].status == "PASS"


@pytest.mark.parametrize("junk", [5, ["2026-12-08T15:00:00Z"], {"a": 1}, True])
def test_a_non_text_publish_at_is_unchecked(junk):
    video = good_video()
    video["status"]["publishAt"] = junk
    assert check(fake=Fake(video=video))[1]["publish_at"].status == "UNCHECKED"
    assert check(expected(publish_at="2026-12-08T10:00:00-05:00"), Fake(video=video))[1]["publish_at"].status == "UNCHECKED"


@pytest.mark.parametrize("cat", ["abc", "28.0", "", 28, ["28"]])
def test_category_id_must_be_a_string_of_digits(cat):
    video = good_video()
    video["snippet"]["categoryId"] = cat
    assert check(fake=Fake(video=video))[1]["category"].status == "UNCHECKED"


FIELDS = [
    ("snippet", "channelId", "channel"), ("snippet", "title", "title"), ("snippet", "description", "description"),
    ("snippet", "categoryId", "category"), ("snippet", "defaultLanguage", "language"),
    ("snippet", "defaultAudioLanguage", "language"), ("snippet", "tags", "tags"),
    ("snippet", "liveBroadcastContent", "live_broadcast"), ("snippet", "thumbnails", "thumbnail"),
    ("status", "uploadStatus", "upload_status"), ("status", "privacyStatus", "privacy"),
    ("status", "license", "license"), ("status", "embeddable", "embeddable"),
    ("status", "publicStatsViewable", "public_stats"), ("status", "madeForKids", "made_for_kids"),
    ("status", "selfDeclaredMadeForKids", "made_for_kids"), ("status", "containsSyntheticMedia", "ai_disclosure"),
    ("status", "failureReason", "processing_errors"), ("status", "rejectionReason", "processing_errors"),
    ("status", "publishAt", "publish_at"), ("recordingDetails", "recordingDate", "recording_date"),
    ("contentDetails", "duration", "duration"), ("contentDetails", "definition", "definition"),
    ("contentDetails", "contentRating", "age_restriction"), ("rating", "ytRating", "age_restriction"),
    ("top", "paidProductPlacementDetails", "paid_promotion"),
]
VALUES = [5, 0, 1.5, True, False, [], [1], ["sales", "presales"], {}, {"sales": 1, "presales": 2}, None, "x", "",
          "PT1H0M8S", "hd", "en-US", "en", "processed", "private", "none", "youtube", "28", "2026-11-20T00:00:00Z",
          "Episode 46 | Jenny White", DESC, CHANNEL, "ytAgeRestricted"]


def _original(container, key):
    video = good_video()
    return video.get(container, {}).get(key) if container in video else None


def _legit_pass(container, key, junk, original) -> bool:
    """True when a PASS is the right answer for this value: it has the exact expected type and matches, or it is
    an absent/null value where absence genuinely means "no problem"."""
    if key in ("failureReason", "rejectionReason", "publishAt"):
        return junk is None
    if key == "contentRating":
        return junk is None or (isinstance(junk, dict) and (junk.get("ytRating") is None or
                                isinstance(junk.get("ytRating"), str) and junk["ytRating"] != "ytAgeRestricted"))
    if key == "ytRating":
        return junk is None or (isinstance(junk, str) and junk != "ytAgeRestricted")
    if key == "paidProductPlacementDetails":
        return False
    if key in ("defaultLanguage", "defaultAudioLanguage"):
        return isinstance(junk, str) and yv.language_equivalent("en-US", junk)
    return type(junk) is type(original) and junk == original


@pytest.mark.parametrize("container,key,field", FIELDS, ids=lambda x: x if isinstance(x, str) else None)
def test_a_check_passes_only_for_the_exact_type_and_a_matching_value(container, key, field, local_thumb):
    import copy
    original = _original(container, key)
    for junk in VALUES:
        video = copy.deepcopy(good_video())
        if container == "top":
            video[key] = junk
        elif container == "rating":
            video["contentDetails"]["contentRating"] = {key: junk}
        else:
            video[container][key] = junk
        try:
            report = yv.check_video(expected(thumbnail=local_thumb), VID, Fake(video=video), "tok")
        except yv.VerifyError:
            assert key == "thumbnails", f"{container}.{key}={junk!r} refused the whole report"
            continue
        by = {c.field: c for c in report.checks}
        if by[field].status == "PASS":
            assert _legit_pass(container, key, junk, original), f"{container}.{key}={junk!r} gave PASS on {field}"
        if field != "definition" and by[field].status != "PASS":
            assert not report.ready


# F-25: a thumbnail URL on another host only makes the thumbnail UNCHECKED.

@pytest.mark.parametrize("url", ["https://i9.ytimg.com/vi/x/maxresdefault.jpg", "http://i.ytimg.com/vi/x/a.jpg",
                                 "https://evil.example/x.png", "https://i.ytimg.com.evil.example/x.png"])
def test_a_thumbnail_url_on_another_host_is_unchecked_and_keeps_the_rest_of_the_report(local_thumb, url):
    video = good_video()
    video["snippet"]["thumbnails"] = {"maxres": {"url": url, "width": 1280, "height": 720}}
    fake = Fake(video=video)
    report, by, _ = check(expected(thumbnail=local_thumb), fake)
    assert by["thumbnail"].status == "UNCHECKED" and "unexpected thumbnail host" in by["thumbnail"].detail
    assert by["title"].status == "PASS" and by["comments"].status == "PASS"
    assert not any(u.startswith(url[:12]) and "ytimg" not in u for _, u, _ in fake.calls)


# F-23: the per-channel rule on its own.

def test_a_one_channel_shift_of_nine_trips_only_the_channel_rule(tmp_path):
    local = flat((100, 100, 100))
    m = yv.thumbnail_metrics(Image.open(io.BytesIO(local)).convert("RGB"), Image.new("RGB", (160, 90), (100, 100, 109)))
    assert yv.thumbnail_failures(m) == ["channel"], m
    assert thumb_check(tmp_path, local, flat((100, 100, 109))).status == "FAIL"
    assert thumb_check(tmp_path, local, flat((100, 100, 108))).status == "PASS"
    assert thumb_check(tmp_path, local, flat((109, 100, 100))).status == "FAIL"
    assert thumb_check(tmp_path, local, flat((100, 109, 100))).status == "FAIL"


# F-24, F-27: a thumbnail FAIL has a way forward; a skip is loud and only for the thumbnail.

def test_a_thumbnail_fail_tells_the_owner_how_to_proceed(local_thumb):
    fake = Fake()
    fake.thumb_bytes = gradient(invert=True)
    _, by, _ = check(expected(thumbnail=local_thumb), fake)
    d = by["thumbnail"].detail
    assert by["thumbnail"].status == "FAIL" and "by eye" in d and "--skip-thumbnail" in d


def test_skip_thumbnail_is_skipped_loudly_fetches_nothing_and_is_ready(local_thumb):
    fake = Fake()
    fake.thumb_bytes = gradient(invert=True)
    report, by, _ = check(expected(thumbnail=local_thumb), fake, skip_thumbnail=True)
    assert by["thumbnail"].status == "SKIPPED" and "SKIPPED by owner" in by["thumbnail"].detail
    assert not any("ytimg" in c[1] for c in fake.calls)
    assert report.ready and report.skipped == ["thumbnail"]
    assert "READY TO PUBLISH (thumbnail skipped by owner)" in report.render()


def test_skip_thumbnail_never_forgives_another_field(local_thumb):
    video = good_video()
    video["status"]["embeddable"] = False
    report, by, _ = check(expected(thumbnail=local_thumb), Fake(video=video), skip_thumbnail=True)
    assert by["embeddable"].status == "FAIL" and not report.ready
    assert "NOT READY" in report.render()


def test_a_plain_ready_banner_has_no_skip_note(local_thumb):
    report, _, _ = check(expected(thumbnail=local_thumb))
    assert "thumbnail skipped" not in report.render() and "READY TO PUBLISH" in report.render()


def test_json_marks_a_skipped_thumbnail(local_thumb):
    report, _, _ = check(expected(thumbnail=local_thumb), skip_thumbnail=True)
    doc = report.to_json(episode=1, video_id=VID)
    assert doc["ready"] is True and doc["skipped"] == ["thumbnail"]
    assert [c["status"] for c in doc["checks"] if c["field"] == "thumbnail"] == ["SKIPPED"]


def test_processing_errors_need_the_status_part():
    video = good_video()
    del video["status"]
    assert check(fake=Fake(video=video))[1]["processing_errors"].status == "UNCHECKED"


def test_eq_itself_refuses_a_number_for_a_boolean():
    assert yv._eq("x", True, 1, "l").status == "FAIL"
    assert yv._eq("x", False, 0, "l").status == "FAIL"
    assert yv._eq("x", True, True, "l").status == "PASS"


def test_an_unforeseen_exception_in_one_check_becomes_unchecked_and_the_rest_still_run(monkeypatch):
    def boom(*a, **k):
        raise TypeError("surprise")
    monkeypatch.setattr(yv, "_check_tags", boom)
    report, by, _ = check()
    assert by["tags"].status == "UNCHECKED" and "unexpected response shape" in by["tags"].detail
    assert by["title"].status == "PASS" and not report.ready
