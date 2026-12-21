"""Buffer client: retries, writes that are never retried, dedup, caps, Eastern times, text rules, key safety.

Why these matter: a double post is public and cannot be unsent, so every guard here exists to stop a second
create_post, a post in the wrong time zone, a post with a hidden character, or a key in a log file.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import httpx
import pytest

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib.buffer_client import (
    BufferClient, BufferError, BufferRateLimited, BufferRefused, CapReached, ChannelError, DuplicatePost,
    OutcomeUnknown,
)
from tests.buffer_fakes import CH_CHAD, CH_PAGE, CH_YT, FAR_FUTURE, ORG_ID, TEST_KEY, FakeBuffer

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def client(fake: FakeBuffer, sleeps: list[float] | None = None) -> BufferClient:
    return BufferClient(TEST_KEY, transport=fake.transport(), sleep=(sleeps.append if sleeps is not None else
                                                                     (lambda s: None)))


# ---- retries: reads back off on 429, writes never retry -------------------------------------------

def test_a_read_backs_off_on_429_and_then_succeeds():
    fake = FakeBuffer()
    fake.throttle["get_account"] = [7]
    sleeps: list[float] = []
    with client(fake, sleeps) as c:
        acct = c.get_account()
    assert acct["organizations"][0]["id"] == ORG_ID
    assert len(fake.tool_calls("get_account")) == 2
    assert 7 <= sleeps[0] <= 12  # Retry-After plus jitter


def test_a_read_with_a_retry_after_past_the_cap_is_surfaced_not_slept_on():
    fake = FakeBuffer()
    fake.throttle["list_channels"] = [bc.MAX_WAIT_S + 1]
    sleeps: list[float] = []
    with client(fake, sleeps) as c, pytest.raises(BufferRateLimited) as info:
        c.list_channels(ORG_ID)
    assert info.value.retry_after == bc.MAX_WAIT_S + 1 and sleeps == []
    assert len(fake.tool_calls("list_channels")) == 1


def test_retry_after_as_an_http_date_is_read_as_seconds_from_now():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    assert bc.retry_after_seconds("120") == 120
    assert bc.retry_after_seconds("Sat, 05 Dec 2026 12:01:30 GMT", now=now) == 90
    assert bc.retry_after_seconds("Sat, 05 Dec 2026 11:00:00 GMT", now=now) == 0  # in the past
    assert bc.retry_after_seconds("not a time", now=now) == 0
    assert bc.retry_after_seconds(None, now=now) == 0


def test_a_read_429_with_an_http_date_backs_off_for_that_long():
    fake = FakeBuffer()
    fake.throttle_header["get_account"] = ["Wed, 21 Oct 2037 07:28:10 GMT"]  # far away: surfaced, not slept
    with client(fake, []) as c, pytest.raises(BufferRateLimited) as info:
        c.get_account()
    assert info.value.retry_after > bc.MAX_WAIT_S


def test_create_post_on_429_is_never_retried():
    """Why: a retried create_post can publish a second copy of a post that cannot be unsent."""
    fake = FakeBuffer()
    fake.throttle["create_post"] = [5, 5, 5]
    sleeps: list[float] = []
    with client(fake, sleeps) as c, pytest.raises(BufferRateLimited, match="Not retried"):
        c.create_post({"channelId": CH_PAGE, "text": "x", "dueAt": "2031-01-01T10:00:00-05:00"})
    assert len(fake.tool_calls("create_post")) == 1 and sleeps == []


def test_create_post_timeout_is_reported_as_outcome_unknown_and_not_retried():
    fake = FakeBuffer()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("method") == "tools/call":
            seen.append(body["params"]["name"])
            raise httpx.ReadTimeout("slow", request=request)
        return fake.handler(request)
    with BufferClient(TEST_KEY, transport=httpx.MockTransport(handler), sleep=lambda s: None) as c:
        with pytest.raises(OutcomeUnknown, match="list_posts"):
            c.create_post({"channelId": CH_PAGE, "text": "x"})
    assert seen == ["create_post"]


def test_a_create_post_request_waits_longer_than_a_read_before_it_gives_up():
    """Why: a create that is slow to answer is not a failed create. 60 s would give up on a post Buffer accepted."""
    seen: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})
        if body.get("method") == "tools/call":
            seen.append(request.extensions["timeout"]["read"])
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {"content": [
                {"type": "text", "text": json.dumps({"post": {"id": "p1"}})}]}})
        return httpx.Response(202)
    with BufferClient(TEST_KEY, transport=httpx.MockTransport(handler)) as c:
        c.create_post({"channelId": CH_PAGE, "text": "x"})
    assert seen and seen[0] > 60 and seen[0] == bc.WRITE_TIMEOUT_S


def test_a_write_answered_with_a_server_error_is_outcome_unknown():
    fake = FakeBuffer()
    fake.create_status = 503
    with client(fake) as c, pytest.raises(OutcomeUnknown, match="HTTP 503"):
        c.create_post({"channelId": CH_PAGE, "text": "x"})
    assert len(fake.tool_calls("create_post")) == 1


def test_a_write_answer_that_is_not_json_is_outcome_unknown_not_a_crash():
    fake = FakeBuffer()
    fake.create_answer = "<html>gateway</html>"
    with client(fake) as c, pytest.raises(OutcomeUnknown, match="could not be read"):
        c.create_post({"channelId": CH_PAGE, "text": "x"})


def test_a_write_answer_with_no_result_is_outcome_unknown():
    fake = FakeBuffer()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("method") == "tools/call" and body["params"]["name"] == "create_post":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2})
        return fake.handler(request)
    with BufferClient(TEST_KEY, transport=httpx.MockTransport(handler)) as c, \
            pytest.raises(OutcomeUnknown, match="no result"):
        c.create_post({"channelId": CH_PAGE, "text": "x"})


def test_a_write_that_buffer_refuses_in_its_own_words_is_a_refusal_not_an_unknown():
    fake = FakeBuffer()
    fake.isError["create_post"] = "channel is locked"
    with client(fake) as c, pytest.raises(BufferRefused, match=r"^create_post failed: channel is locked$"):
        c.create_post({"channelId": CH_PAGE, "text": "x"})


def test_session_header_is_sent_only_when_the_server_gave_one():
    fake = FakeBuffer()
    fake.session_id = None
    with client(fake) as c:
        c.get_account()
    assert None in fake.session_headers and "none" not in fake.session_headers
    assert all(h is None for h in fake.session_headers)


def test_session_header_is_echoed_on_later_requests_when_the_server_gave_one():
    fake = FakeBuffer()
    with client(fake) as c:
        c.get_account()
        c.get_account()
    assert fake.session_headers[-1] == "sess-1"


def test_only_allowlisted_tools_can_be_called():
    fake = FakeBuffer()
    with client(fake) as c, pytest.raises(BufferError, match="allowlist"):
        c.call("delete_post", {"postId": "x"})


# ---- key handling: never in an error, never in the wrong place -------------------------------------

def test_a_tool_error_that_echoes_the_key_is_scrubbed():
    fake = FakeBuffer()
    fake.isError["list_channels"] = f"bad token {TEST_KEY} rejected"
    with client(fake) as c, pytest.raises(BufferError) as info:
        c.list_channels(ORG_ID)
    assert TEST_KEY not in str(info.value) and "<redacted>" in str(info.value)


def test_the_key_is_sent_only_as_a_bearer_header_on_each_request():
    fake = FakeBuffer()
    with client(fake) as c:
        c.get_account()
    assert set(fake.auth_headers) == {f"Bearer {TEST_KEY}"}


def test_a_401_says_the_key_was_refused_without_echoing_it(monkeypatch):
    def handler(request):
        if b"initialize" in request.content:
            return httpx.Response(401, json={"error": f"no {TEST_KEY}"})
        return httpx.Response(200)
    c = BufferClient(TEST_KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(BufferError) as info:
        c.get_account()
    assert "refused the key" in str(info.value) and TEST_KEY not in str(info.value)


def test_load_key_reads_the_env_file_and_names_the_variable_when_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("BUFFER_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(f"OTHER=1\nBUFFER_API_KEY='{TEST_KEY}'\n")
    env.chmod(0o600)
    assert bc.load_key(env) == TEST_KEY
    env.write_text("OTHER=1\n")
    with pytest.raises(BufferError) as info:
        bc.load_key(env)
    assert "BUFFER_API_KEY" in str(info.value) and TEST_KEY not in str(info.value)


def test_load_key_refuses_an_env_file_other_people_or_the_group_can_read(tmp_path, monkeypatch):
    """Why: a readable .env is a readable key. The file must be 0600 and owned by the user, or it is not read."""
    monkeypatch.delenv("BUFFER_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(f"BUFFER_API_KEY={TEST_KEY}\n")
    env.chmod(0o644)
    with pytest.raises(BufferError, match="unsafe"):
        bc.load_key(env)
    assert TEST_KEY not in str(pytest.raises(BufferError, bc.load_key, env).value)


def test_load_key_refuses_a_symlinked_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("BUFFER_API_KEY", raising=False)
    real = tmp_path / "real.env"
    real.write_text(f"BUFFER_API_KEY={TEST_KEY}\n")
    real.chmod(0o600)
    link = tmp_path / ".env"
    link.symlink_to(real)
    with pytest.raises(BufferError, match="unsafe"):
        bc.load_key(link)


def test_an_exported_key_wins_and_the_file_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setenv("BUFFER_API_KEY", "from-the-shell")
    assert bc.load_key(tmp_path / "missing.env") == "from-the-shell"


# ---- dedup: refuse a second identical post, with a +-2 minute window and per-media identity -----

def _node(**kw):
    base = {"id": "n1", "channelId": CH_PAGE, "text": "Episode is live", "dueAt": "2027-01-10T10:00:00-05:00",
            "status": "sent", "assets": []}
    base.update(kw)
    return base


def test_dedup_refuses_the_same_channel_text_and_time_even_across_timezone_spellings():
    fake = FakeBuffer()
    fake.posts = [_node(dueAt="2027-01-10T15:00:00.000Z")]  # the same instant as 10:00 Eastern
    with client(fake) as c, pytest.raises(DuplicatePost, match="already exists"):
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")
    name, args = fake.calls[-1]
    assert name == "list_posts" and args["channelIds"] == [CH_PAGE]
    assert "dueAt" in args and "createdAt" not in args  # no createdAt limit: an old post still counts


@pytest.mark.parametrize("status", ["error", "draft", "needs_approval", "sent"])
def test_dedup_ignores_status_so_an_errored_or_draft_twin_still_counts(status):
    fake = FakeBuffer()
    fake.posts = [_node(status=status)]
    with client(fake) as c, pytest.raises(DuplicatePost):
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")


def test_dedup_folds_whitespace_in_the_text():
    fake = FakeBuffer()
    fake.posts = [_node(text="Episode\n  is   live ")]
    with client(fake) as c, pytest.raises(DuplicatePost):
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")


@pytest.mark.parametrize("override", [{"channelId": CH_YT}, {"text": "Different words"},
                                      {"dueAt": "2027-01-10T10:03:00-05:00"}])
def test_dedup_lets_through_a_post_that_differs_in_channel_text_or_time(override):
    fake = FakeBuffer()
    fake.posts = [_node(**override)]
    with client(fake) as c:
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")


def test_dedup_window_is_two_minutes_either_side():
    fake = FakeBuffer()
    fake.posts = [_node(dueAt="2027-01-10T10:02:00-05:00")]
    with client(fake) as c, pytest.raises(DuplicatePost):
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")


def test_clip_variants_do_not_block_each_other():
    """V and H of one clip share text and time on the same channel. Only the media tells them apart."""
    v_url = "https://drive.usercontent.google.com/download?id=AAA&export=download&confirm=t"
    h_url = "https://drive.usercontent.google.com/download?id=BBB&export=download&confirm=t"
    fake = FakeBuffer()
    fake.posts = [_node(id="v1", text="Clip text", assets=[{"video": {"url": v_url}}])]
    with client(fake) as c:
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Clip text",
                               due_at="2027-01-10T10:00:00-05:00", media=h_url)
        with pytest.raises(DuplicatePost):
            bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Clip text",
                                   due_at="2027-01-10T10:00:00-05:00", media=v_url)


def test_dedup_pages_through_every_page_before_deciding():
    fake = FakeBuffer()
    fake.page_size = 2
    fake.posts = [_node(id=f"x{i}", text=f"other {i}", channelId=CH_PAGE) for i in range(3)] + \
                 [_node(id="hit", channelId=CH_PAGE)]
    with client(fake) as c, pytest.raises(DuplicatePost, match="hit"):
        bc.check_not_duplicate(c, ORG_ID, channel_id=CH_PAGE, text="Episode is live",
                               due_at="2027-01-10T10:00:00-05:00")
    assert len(fake.tool_calls("list_posts")) >= 2


def test_a_page_that_says_more_but_gives_no_cursor_fails_loud():
    fake = FakeBuffer()
    orig = fake._tool

    def tool(name, args):
        if name == "list_posts":
            return {"edges": [], "pageInfo": {"hasNextPage": True, "endCursor": None}}
        return orig(name, args)
    fake._tool = tool
    with client(fake) as c, pytest.raises(BufferError, match="no cursor"):
        c.list_posts(ORG_ID)


# ---- caps: the plan's scheduled-post cap ------------------------------------------------------------

def test_the_scheduled_cap_refuses_when_the_new_posts_would_exceed_it():
    fake = FakeBuffer()
    fake.scheduled(9)
    with client(fake) as c:
        org = {"limits": {"scheduledPosts": 10}}
        bc.check_capacity(c, ORG_ID, org, 1)  # 9 + 1 = 10 is allowed
        with pytest.raises(CapReached, match="needs 2 slots; 1 are free"):
            bc.check_capacity(c, ORG_ID, org, 2)  # 9 + 2 = 11 is not


def test_the_cap_refusal_says_when_the_earliest_slot_frees():
    fake = FakeBuffer()
    fake.scheduled(9, due="2030-06-01T09:00:00-04:00")
    fake.posts[3]["dueAt"] = "2030-05-02T08:30:00-04:00"  # the soonest one
    with client(fake) as c, pytest.raises(CapReached) as info:
        bc.check_capacity(c, ORG_ID, {"limits": {"scheduledPosts": 10}}, 3)
    msg = str(info.value)
    assert "2030-05-02T08:30:00-04:00" in msg and "freeing a slot" in msg and "cap 10" in msg


def test_capacity_reports_headroom_and_the_soonest_scheduled_dueAt():
    fake = FakeBuffer()
    fake.scheduled(4, due="2030-06-01T09:00:00-04:00")
    with client(fake) as c:
        cap = bc.capacity(c, ORG_ID, {"limits": {"scheduledPosts": 10}})
    assert (cap.cap, cap.scheduled, cap.free) == (10, 4, 6)
    assert cap.earliest_due == "2030-06-01T09:00:00-04:00"


def test_a_plan_without_a_reported_cap_is_refused_rather_than_guessed():
    fake = FakeBuffer()
    with client(fake) as c, pytest.raises(BufferRefused, match="cap"):
        bc.check_capacity(c, ORG_ID, {"limits": {}}, 1)


# ---- Eastern due times, whatever the machine's zone ---------------------------------------------

@pytest.fixture
def tokyo(monkeypatch):
    """The machine is in Tokyo. Publish times must still be Eastern, because that is what the show uses."""
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.delenv("TZ")
    time.tzset()


def test_a_naive_publish_time_is_eastern_under_tokyo_in_winter_and_summer(tokyo):
    assert bc.eastern_due_at("2027-01-10T10:00", now=NOW) == "2027-01-10T10:00:00-05:00"
    assert bc.eastern_due_at("2027-07-10T10:00", now=NOW) == "2027-07-10T10:00:00-04:00"


def test_an_aware_publish_time_is_converted_to_eastern(tokyo):
    assert bc.eastern_due_at("2027-01-10T15:00:00Z", now=NOW) == "2027-01-10T10:00:00-05:00"


def test_a_publish_time_in_the_past_is_refused(tokyo):
    with pytest.raises(BufferRefused, match="not in the future"):
        bc.eastern_due_at("2020-01-10T10:00", now=NOW)


# ---- the one text check, and the platform limits -------------------------------------------------

@pytest.mark.parametrize("text", ["pay​pal", "rtl‮abc", "bom﻿", "a\x07b"])
def test_hidden_and_control_characters_are_refused(text):
    with pytest.raises(BufferRefused, match="control or format"):
        bc.validate_public_text(text, field="x")


def test_a_tab_or_newline_is_fine_in_long_form_text_but_not_in_a_title():
    bc.validate_public_text("line one\nline two\tend", field="x")
    with pytest.raises(BufferRefused):
        bc.validate_public_text("two\nlines", field="title", multiline=False)


def test_a_raw_link_in_public_text_is_refused():
    with pytest.raises(BufferRefused, match="raw URL"):
        bc.validate_public_text("listen at https://example.com/ep", field="x")


def test_an_unlisted_mention_is_refused_and_an_allowlisted_one_passes():
    with pytest.raises(BufferRefused):
        bc.validate_public_text("thanks @someone", field="x", handles=["guest"])
    bc.validate_public_text("thanks @guest", field="x", handles=["guest"])


def test_an_empty_field_is_refused():
    with pytest.raises(BufferRefused, match="empty"):
        bc.validate_public_text("   ", field="LinkedIn text")


def test_length_limits_count_utf16_units_so_emoji_count_double():
    assert bc.utf16_len("a\U0001F600") == 3
    bc.validate_public_text("a" * 3000, field="x", limit=bc.LINKEDIN_TEXT_MAX)
    with pytest.raises(BufferRefused, match="UTF-16"):
        bc.validate_public_text("a" * 2999 + "\U0001F600", field="x", limit=bc.LINKEDIN_TEXT_MAX)


def test_youtube_title_limit_counts_utf16_units():
    bc.youtube_metadata("a" * 98 + "\U0001F600", "d")  # 98 + 2 = 100: allowed
    with pytest.raises(BufferRefused, match="100"):
        bc.youtube_metadata("a" * 99 + "\U0001F600", "d")  # 101


def test_youtube_description_limit_is_5000():
    bc.youtube_metadata("t", "d" * 5000)
    with pytest.raises(BufferRefused, match="5000"):
        bc.youtube_metadata("t", "d" * 5001)


def test_youtube_metadata_carries_category_privacy_and_made_for_kids_false():
    meta = bc.youtube_metadata("Title", "Desc")["youtube"]
    assert meta == {"type": "short", "title": "Title", "categoryId": "22", "privacy": "public", "madeForKids": False}


def test_youtube_refuses_angle_brackets_in_title_or_description():
    with pytest.raises(BufferRefused, match="'<' or '>'"):
        bc.youtube_metadata("Standardized <tests>", "ok")
    with pytest.raises(BufferRefused, match="'<' or '>'"):
        bc.youtube_metadata("ok", "value > 3")


def test_create_args_are_a_scheduled_custom_post_with_an_explicit_channel():
    args = bc.build_create_args(channel_id=CH_PAGE, text="hi", due_at="2031-01-01T10:00:00-05:00",
                                assets=bc.linkedin_video_assets("https://u/v.mov"))
    assert args["mode"] == "customScheduled" and args["schedulingType"] == "automatic"
    assert args["channelId"] == CH_PAGE and args["assets"] == [{"video": {"url": "https://u/v.mov"}}]


# ---- channels: by service, type and exact name; fail loud on missing or ambiguous --------------------

def test_channels_resolve_by_service_type_and_name():
    fake = FakeBuffer()
    with client(fake) as c:
        chans = bc.resolve_channels(c, ORG_ID, ("youtube", "linkedin_page", "linkedin_profile"))
    assert chans["youtube"].id == CH_YT and chans["linkedin_page"].id == CH_PAGE
    assert chans["linkedin_profile"].id == CH_CHAD


def test_the_personal_profile_is_matched_by_its_exact_name_not_its_display_name(monkeypatch):
    monkeypatch.delenv(bc.PROFILE_ENV, raising=False)
    fake = FakeBuffer()
    fake.channels[2] = dict(fake.channels[2], name="Chad", displayName="ctindel")  # the wrong way round
    with client(fake) as c, pytest.raises(ChannelError, match="ctindel"):
        bc.resolve_channels(c, ORG_ID, ("linkedin_profile",))


def test_a_profile_named_chad_is_not_the_profile_the_default_points_at(monkeypatch):
    monkeypatch.delenv(bc.PROFILE_ENV, raising=False)
    fake = FakeBuffer()
    fake.channels[2] = dict(fake.channels[2], name="Chad Tindel", displayName="Chad Tindel")
    with client(fake) as c, pytest.raises(ChannelError):
        bc.resolve_channels(c, ORG_ID, ("linkedin_profile",))


def test_the_profile_name_can_be_overridden_by_environment(monkeypatch):
    monkeypatch.setenv(bc.PROFILE_ENV, "Chad Tindel")
    fake = FakeBuffer()
    fake.channels[2] = dict(fake.channels[2], name="Chad Tindel")
    with client(fake) as c:
        assert bc.resolve_channels(c, ORG_ID, ("linkedin_profile",))["linkedin_profile"].id == CH_CHAD


def test_a_missing_channel_is_named_in_the_error(monkeypatch):
    monkeypatch.delenv(bc.PROFILE_ENV, raising=False)
    fake = FakeBuffer()
    fake.channels = [c for c in fake.channels if c["type"] != "profile"]
    with client(fake) as c, pytest.raises(ChannelError, match="LinkedIn profile") as info:
        bc.resolve_channels(c, ORG_ID)
    assert "'ctindel'" in str(info.value)


def test_two_matching_profiles_are_ambiguous_not_guessed():
    fake = FakeBuffer()
    fake.channels.append(dict(fake.channels[2], id="65b945d33769a83b9642f999"))
    with client(fake) as c, pytest.raises(ChannelError, match="ambiguous"):
        bc.resolve_channels(c, ORG_ID)


def test_a_disconnected_channel_is_refused():
    fake = FakeBuffer()
    fake.channels[0] = dict(fake.channels[0], isDisconnected=True)
    with client(fake) as c, pytest.raises(ChannelError, match="disconnected"):
        bc.resolve_channels(c, ORG_ID, ("youtube",))


def test_two_organizations_are_ambiguous():
    fake = FakeBuffer()
    fake._tool = lambda name, args: {"organizations": [{"id": ORG_ID}, {"id": "65b945d33769a83b9642f0aa"}]}
    with client(fake) as c, pytest.raises(ChannelError, match="exactly one"):
        bc.resolve_org(c)


def test_post_id_is_read_only_when_buffer_returns_one():
    assert bc.post_id_of({"post": {"id": "abc"}}) == "abc"
    with pytest.raises(BufferRefused, match="did not create"):
        bc.post_id_of({"message": "channel locked"})
    with pytest.raises(bc.OutcomeUnknown, match="no post id"):
        bc.post_id_of({})


def test_the_rate_limit_numbers_are_read_from_the_response():
    fake = FakeBuffer()
    with client(fake) as c:
        c.get_account()
        assert c.last_rate_limit == [{"remaining": 140, "resetSeconds": 800}]


@pytest.mark.parametrize("text", [
    "see x.softwareinblue.com.evil.io today",
    "see https://softwareinblue.com.evil.io/go now",
    "see softwareinblue.com.evil.io now",
])
def test_a_lookalike_of_the_show_domain_is_a_raw_link(text):
    """Why (CR-L): the show's own domain is removed only as a whole token. A host that merely starts with it is a link."""
    with pytest.raises(bc.BufferRefused, match="raw URL not allowed"):
        bc.validate_public_text(text, field="t")


def test_the_show_link_itself_is_allowed():
    bc.validate_public_text("visit https://softwareinblue.com/ep today", field="t")
    bc.validate_public_text("visit softwareinblue.com today", field="t")


def test_the_buffer_key_path_is_read_when_the_key_is_loaded_not_when_the_module_loaded(tmp_path, monkeypatch):
    """Why (SEC-L2): a test that patches ENV_PATH must be honoured; a default argument captured at import is not."""
    env = tmp_path / "guard.env"
    env.write_text("BUFFER_API_KEY=bfr-from-the-patched-path\n")
    env.chmod(0o600)
    monkeypatch.setattr(bc, "ENV_PATH", env)
    assert bc.load_key() == "bfr-from-the-patched-path"


# ---- the live server wraps every reply as [payload, rateLimit] -------------------------------------
# Why: schedule-clips crashed in resolve_org (AttributeError on a list) because the live Buffer MCP server answers
# get_account and list_channels as [payload, {"rateLimit": ...}]. The client must unwrap it for every caller.

@pytest.mark.parametrize("wrapped", [False, True])
def test_every_typed_read_returns_the_payload_in_both_reply_shapes(wrapped):
    fake = FakeBuffer()
    fake.wrapped = wrapped
    fake.posts = [{"id": "p1", "channelId": CH_YT, "text": "t", "dueAt": FAR_FUTURE, "status": "scheduled", "assets": []}]
    with client(fake) as c:
        acct = c.get_account()
        channels = c.list_channels(ORG_ID)
        posts = c.list_posts(ORG_ID)
        org_id, org = bc.resolve_org(c)
    assert isinstance(acct, dict) and acct["organizations"][0]["id"] == ORG_ID
    assert [ch.id for ch in channels] == [CH_YT, CH_PAGE, CH_CHAD]
    assert [p["id"] for p in posts] == ["p1"]
    assert org_id == ORG_ID and org["name"] == "My Organization"


def test_a_wrapped_reply_still_records_the_rate_limit():
    fake = FakeBuffer()
    fake.wrapped = True
    with client(fake) as c:
        c.get_account()
        assert c.last_rate_limit == [{"remaining": 140, "resetSeconds": 800}]


def test_a_wrapped_empty_list_is_an_empty_list_not_an_error():
    fake = FakeBuffer()
    fake.wrapped = True
    fake.channels = []
    with client(fake) as c:
        assert c.list_channels(ORG_ID) == []


def test_a_wrapped_refusal_is_still_a_refusal_and_a_wrapped_create_still_returns_the_post():
    # Why: a write answered in the live shape must still end as BufferRefused (nothing created) or as the new post,
    # never as an OutcomeUnknown from a shape the client failed to read.
    fake = FakeBuffer()
    fake.wrapped = True
    with client(fake) as c:
        post = c.create_post({"organizationId": ORG_ID, "channelId": CH_YT, "text": "t"})
    assert post["post"]["status"] == "scheduled"
    fake = FakeBuffer()
    fake.wrapped = True
    fake.isError["create_post"] = "channel is locked"
    with client(fake) as c, pytest.raises(BufferRefused, match=r"^create_post failed: channel is locked$"):
        c.create_post({"organizationId": ORG_ID, "channelId": CH_YT, "text": "t"})
