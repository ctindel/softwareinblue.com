"""publish-episode-socials and top-up-clip-socials through the real typer app, against the Buffer fakes.

Why, in short: an announcement must never post the full episode video or LinkedIn (which the owner posts by hand),
must refuse unset links unless told otherwise, and a rerun must never post twice. The top-up must fill only the free
slots of each account, keep the cadence, never move an approved Asana task, and never mark one complete.
"""
from __future__ import annotations

import copy
from datetime import date
from types import SimpleNamespace

import pytest
from PIL import Image
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import asana_client
from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import clip_files
from scripts.podcast_lib.commands import publish_episode_socials as pes
from tests.buffer_fakes import CH_IG, CH_X
from tests.test_buffer_commands import person, set_yaml, world, yaml_of  # noqa: F401 (world is a fixture)

RUNNER = CliRunner()
IMAGE_URL = "https://softwareinblue.com/img/episode/default-social.jpg"
ANNOUNCE = ["publish-episode-socials", "46", "--publish-at", "2031-01-10T10:00"]


def run(*args: str):
    return RUNNER.invoke(app, list(args))


@pytest.fixture
def static(world, tmp_path, monkeypatch):
    """A cover image of ratio 1.9 (inside Instagram's 4:5 to 1.91:1) in a temporary static root."""
    root = tmp_path / "static"
    (root / "img" / "episode").mkdir(parents=True)
    Image.new("RGB", (1200, 630)).save(root / "img" / "episode" / "default-social.jpg", "JPEG")
    monkeypatch.setattr(pes, "static_root", lambda: root)
    return root


# ---- publish-episode-socials ---------------------------------------------------------------------

def test_dry_run_announces_on_x_and_instagram_with_the_image_and_no_video(world, static):
    r = run(*ANNOUNCE)
    assert r.exit_code == 0, r.output
    assert "not announced: YouTube" in r.output
    assert "not announced: LinkedIn page and profile" in r.output
    assert "not connected: Facebook episode 46" in r.output  # Facebook is not connected on account b yet
    assert world.fake.tool_calls("create_post") == [] and world.fake_b.tool_calls("create_post") == []


def test_the_announcement_never_carries_a_video_and_never_targets_linkedin_or_youtube(world, static):
    person(world)
    r = run(*ANNOUNCE, "--post")
    assert r.exit_code == 0, r.output
    posts = world.fake_b.tool_calls("create_post")
    assert {p["channelId"] for p in posts} == {CH_X, CH_IG}
    for p in posts:
        assert p["assets"] == [{"image": {"url": IMAGE_URL}}]
        assert "video" not in str(p["assets"])
    assert world.fake.tool_calls("create_post") == []


def test_the_x_post_uses_the_short_text_and_instagram_the_long_one(world, static):
    person(world)
    run(*ANNOUNCE, "--post")
    posts = {p["channelId"]: p for p in world.fake_b.tool_calls("create_post")}
    assert posts[CH_X]["text"] != posts[CH_IG]["text"]
    assert len(posts[CH_X]["text"]) < len(posts[CH_IG]["text"])


def test_unset_links_refuse_the_announcement_unless_the_flag_is_given(world, static):
    set_yaml(world, lambda m: m["episode"]["links"].pop("spotify"))
    r = run(*ANNOUNCE)
    assert r.exit_code == 2 and "episode links are unset (spotify)" in r.output
    assert world.fake_b.calls == []


def test_the_flag_drops_the_placeholder_lines_and_says_which_were_dropped(world, static):
    set_yaml(world, lambda m: m["episode"]["links"].pop("spotify"))
    r = run(*ANNOUNCE, "--allow-missing-links")
    assert r.exit_code == 0, r.output
    assert "dropped placeholder lines (links unset)" in r.output
    payloads = r.output[r.output.index('"text"'):]
    assert "<TBD" not in payloads  # the payloads carry no placeholder; <TBD only appears in the dropped-lines report
    assert "skipped X episode 46: no text is left once the placeholder lines are dropped" in r.output


def test_a_placeholder_line_is_dropped_and_nothing_else():
    text = "Hook line\nWatch: <TBD: episode_spotify>\nSubscribe at https://softwareinblue.com"
    kept, dropped = pes.drop_placeholder_lines(text)
    assert kept == "Hook line\nSubscribe at https://softwareinblue.com"
    assert dropped == ["Watch: <TBD: episode_spotify>"]


def test_instagram_is_skipped_when_the_image_is_outside_its_aspect_range(world, static):
    Image.new("RGB", (300, 1000)).save(static / "img" / "episode" / "default-social.jpg", "JPEG")
    person(world)
    r = run(*ANNOUNCE, "--post")
    assert r.exit_code == 0, r.output
    assert "skipped Instagram episode 46: image 300x1000" in r.output
    assert [p["channelId"] for p in world.fake_b.tool_calls("create_post")] == [CH_X]


def test_the_announcement_is_recorded_per_account_and_channel_and_never_posted_twice(world, static):
    person(world)
    assert run(*ANNOUNCE, "--post").exit_code == 0
    links = yaml_of(world)["episode"]["links"]["buffer"]
    assert set(links) == {"b_x_E", "b_instagram_E"} and links["b_x_E"]["account"] == "b"
    again = run(*ANNOUNCE, "--post")
    assert again.exit_code == 0, again.output
    assert "skipped X episode 46: already recorded" in again.output
    assert len(world.fake_b.tool_calls("create_post")) == 2


def test_the_announcement_without_a_person_creates_nothing(world, static):
    r = run(*ANNOUNCE, "--post")
    assert r.exit_code == 2 and world.fake_b.tool_calls("create_post") == []


def test_a_missing_cover_image_refuses(world, tmp_path, monkeypatch):
    monkeypatch.setattr(pes, "static_root", lambda: tmp_path / "nothing")
    r = run(*ANNOUNCE)
    assert r.exit_code == 2 and "cover image" in r.output


# ---- top-up-clip-socials -------------------------------------------------------------------------

TOPUP = ["top-up-clip-socials", "46", "--start", "2031-01-06", "--time", "07:00"]  # a Monday, far in the future


@pytest.fixture
def three_clips(world, monkeypatch):
    """Clips 1 to 3, each with V and H files, all probing as a 60 s vertical clip. Asana is faked: no network."""
    clip_template = copy.deepcopy(yaml_of(world)["clips"][0])
    clips = []
    for n in (1, 2, 3):
        c = copy.deepcopy(clip_template)
        c["number"] = n
        c["overlay_text"] = f"Clip {n} overlay"
        clips.append(c)
        for v in ("V", "H"):
            (world.media / f"SIB_E46_clip{n}{v}.mov").write_bytes(b"mov")
    set_yaml(world, lambda m: m.__setitem__("clips", clips))
    monkeypatch.setattr(asana_client, "load_token", lambda *a, **k: "token")
    monkeypatch.setattr(asana_client, "AsanaClient", lambda token, writes_enabled=False: object())
    remote = at.Remote(me_gid="me", sections={"Needs approval": "s1", "Scheduled": "s2", "Posted": "s3"},
                       by_key={}, open_unmarked=[])
    state = {"remote": remote, "executed": []}

    def add(key, due, section="s1", completed=False):
        remote.by_key[key] = at.RemoteTask(gid=f"gid-{key}", key=key, name=f"Post {key}", notes="", completed=completed,
                                           due=due, parent_gid=None, section_gid=section)
    state["add"] = add
    monkeypatch.setattr(at, "load_remote", lambda client, *a, **k: state["remote"])

    def fake_execute(client, missing, actions, rem, *a, **k):
        state["executed"].extend(actions)
        return SimpleNamespace(updated=len(actions))
    monkeypatch.setattr(at, "execute", fake_execute)
    world.asana = state
    return world


def test_dry_run_fills_only_the_free_slots_and_leaves_the_rest_pending(three_clips):
    """Why: account b has 4 free slots. Clip 1 needs exactly 4 (X and Instagram, V and H): it fits. Clip 2 does not."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert "account b: 6 of 10 scheduled, 4 free" in r.output
    assert "clip 1: schedule now for 2031-01-06T07:00" in r.output
    assert "clip 2: pending, planned for 2031-01-08T07:00" in r.output
    assert "dry run" in r.output
    assert three_clips.fake.tool_calls("create_post") == [] and three_clips.fake_b.tool_calls("create_post") == []
    assert three_clips.asana["executed"] == []


def test_the_dry_run_shows_asana_due_dates_old_to_new_for_clip_tasks_only(three_clips):
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    three_clips.asana["add"]("ep46/clip1", None)
    three_clips.asana["add"]("ep46/clip2", None)
    three_clips.asana["add"]("ep46/clip3", None, section="s2")  # approved: must not move
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert "asana ep46/clip1: none -> 2031-01-06T07:00" in r.output
    assert "asana ep46/clip3: none stays (not moved (in Scheduled))" in r.output
    assert three_clips.asana["executed"] == []


def test_post_schedules_the_fitting_clip_records_it_and_moves_its_asana_date(three_clips):
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    three_clips.asana["add"]("ep46/clip1", None)
    person(three_clips)
    r = run(*TOPUP, "--post")
    assert r.exit_code == 0, r.output
    created_b = [p for p in three_clips.fake_b.tool_calls("create_post")]
    assert len(created_b) == 4 and {p["dueAt"][:16] for p in created_b} == {"2031-01-06T07:00"}
    recorded = yaml_of(three_clips)["clips"][0]["links"]["buffer"]
    assert {"b_x_V", "b_x_H", "b_instagram_V", "b_instagram_H", "linkedin_page_V"} <= set(recorded)
    assert "clip 2: pending" in r.output
    moved = [a.changes for a in three_clips.asana["executed"] if a.task.key == "ep46/clip1"]
    assert moved == [{"due_at": at.to_wire(at.local_instant(date(2031, 1, 6), "07:00"))}]


def test_a_rerun_plans_nothing_recorded_and_never_posts_twice(three_clips):
    """Why: the top-up runs unattended. A second run must see clip 1 as recorded and not post it again."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    person(three_clips)
    run(*TOPUP, "--post")
    before = len(three_clips.fake.tool_calls("create_post")) + len(three_clips.fake_b.tool_calls("create_post"))
    r = run(*TOPUP, "--post")
    after = len(three_clips.fake.tool_calls("create_post")) + len(three_clips.fake_b.tool_calls("create_post"))
    assert r.exit_code == 0, r.output
    assert after == before


def test_a_post_already_in_buffer_is_recorded_not_posted_again(three_clips):
    """Why: if Buffer already holds the same clip post (say a run that timed out), the top-up records it and does not
    post it again. The rest of the clip still goes out."""
    three_clips.fake_b.scheduled(5, due="2030-06-01T09:00:00-04:00")
    person(three_clips)
    from scripts.podcast_lib.posting import render_clip_post
    meta = yaml_of(three_clips)
    short = render_clip_post(meta, 1, short=True)
    three_clips.fake_b.posts.append({"id": "already1", "channelId": CH_X, "text": short,
                                     "dueAt": "2031-01-06T12:00:00+00:00", "status": "scheduled", "assets": []})
    r = run(*TOPUP, "--post")
    assert r.exit_code == 0, r.output
    assert yaml_of(three_clips)["clips"][0]["links"]["buffer"]["b_x_V"]["post_id"] == "already1"
    assert all(p["text"] != short or p["dueAt"] != "2031-01-06T07:00:00-05:00" for p in three_clips.fake_b.tool_calls("create_post"))


def test_the_top_up_never_marks_an_asana_task_complete(three_clips):
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    three_clips.asana["add"]("ep46/clip1", None)
    person(three_clips)
    run(*TOPUP, "--post")
    assert all("completed" not in (a.changes or {}) for a in three_clips.asana["executed"])


RECORDED_ON_EVERY_CHANNEL = ("linkedin_page_V", "linkedin_profile_V", "linkedin_page_H", "linkedin_profile_H",
                             "b_x_V", "b_x_H", "b_instagram_V", "b_instagram_H")


def test_a_fully_posted_clip_whose_file_is_gone_does_not_stop_the_other_clips(three_clips):
    """Why: a clip already on Buffer on every channel needs no file. The top-up resolved its files anyway, so one
    missing file exited 2 before any clip was planned, and clips 2 and 3 never went out on any later run."""
    three_clips.fake_b.scheduled(0, due="2030-06-01T09:00:00-04:00")
    recorded = {k: {"post_id": f"id-{k}", "account": "b" if k.startswith("b_") else "a",
                    "channel": "softwareinblue", "due_at": "2031-01-06T07:00:00-05:00"}
                for k in RECORDED_ON_EVERY_CHANNEL}
    set_yaml(three_clips, lambda m: m["clips"][0]["links"].__setitem__("buffer", recorded))
    for v in ("V", "H"):
        (three_clips.media / f"SIB_E46_clip1{v}.mov").unlink()
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert "clip 2" in r.output and "clip 3" in r.output


def test_the_rest_of_a_part_posted_clip_keeps_the_day_its_recorded_post_has(three_clips):
    """Why: clip 1's V went out on Monday and its H failed. The H was given the next cadence day, so the two variants
    of one clip went out on different days. The rest of the clip keeps the day its recorded post already has."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    recorded = {"b_x_V": {"post_id": "v1", "account": "b", "channel": "softwareinblue",
                          "due_at": "2031-01-06T07:00:00-05:00"}}
    set_yaml(three_clips, lambda m: m["clips"][0]["links"].__setitem__("buffer", recorded))
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    h_line = next(line for line in r.output.splitlines() if "X clip 1 H" in line)
    assert h_line.endswith("at 2031-01-06T07:00:00-05:00"), h_line


def test_posts_on_one_account_with_the_other_unreadable_exit_1_because_something_was_created(three_clips, monkeypatch):
    """Why: exit 2 means nothing was created. Clip 1 is long enough that only LinkedIn takes it, so account a posts it,
    while account b cannot be read and its clips wait. The run must say something was created: exit 1 (the same rule
    as a run where one account posts and another is refused in publish-clip-socials)."""
    real_probe = clip_files.probe_video

    def per_clip(path, **kw):
        if "clip1" in path.name:
            return clip_files.VideoInfo(1080, 1920, 1300.0)  # over X's and Instagram's limits, under LinkedIn's
        return real_probe(path, **kw)
    monkeypatch.setattr(clip_files, "probe_video", per_clip)
    real_load = bc.load_key

    def no_b(*a, account="a", **k):
        if account == "b":
            raise bc.BufferError("CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY is not set in scripts/podcast_lib/.env")
        return real_load(*a, account=account, **k)
    monkeypatch.setattr(bc, "load_key", no_b)
    person(three_clips)
    r = run(*TOPUP, "--post", "--no-asana")
    assert len(three_clips.fake.tool_calls("create_post")) == 2, r.output
    assert r.exit_code == 1, r.output


def test_an_announcement_with_no_connected_channel_refuses_and_does_not_say_scheduled(world, static):
    """Why (F-5 sweep): the episode announcement printed 'scheduled.' and exited 0 when every planned channel was not
    connected and nothing was created."""
    person(world)
    r = run(*ANNOUNCE, "--post", "--channels", "facebook")
    assert r.exit_code == 2, r.output
    assert "scheduled." not in r.output
    assert world.fake_b.tool_calls("create_post") == []


def test_a_part_posted_clip_whose_recorded_day_has_passed_does_not_stop_the_other_clips(three_clips):
    """Why (F-17): clip 1's V went out on a Monday that is now past and its H failed. Its H was pinned to that past
    instant, and the future check then refused the whole run on every rerun, so clips 2 and 3 never went out and
    --start could not help. Only clip 1 may wait for a person; the others keep their cadence."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    past = "2026-12-07T07:00:00-05:00"  # a Monday before today
    recorded = {"b_x_V": {"post_id": "v1", "account": "b", "channel": "softwareinblue", "due_at": past}}
    set_yaml(three_clips, lambda m: m["clips"][0]["links"].__setitem__("buffer", recorded))
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert "clip 1: its recorded time" in r.output and "has passed" in r.output
    assert "clip 2: schedule now for" in r.output


def test_the_top_up_dry_run_refuses_a_draft_that_the_live_post_would_refuse(three_clips):
    """Why (owner request): the link check ran only on --post, so a draft could pass the dry run and fail live. The dry
    run must apply the same checks and refuse the same draft."""
    set_yaml(three_clips, lambda m: m["templates"].__setitem__(
        "clip_long", m["templates"]["clip_long"] + " See https://example.org/nope"))
    r = run(*TOPUP)
    assert r.exit_code == 2, r.output
    assert "refused: " in r.output and "raw URL not allowed" in r.output


@pytest.mark.quote_gate
def test_the_top_up_refuses_an_episode_whose_clip_has_no_cards(world):
    """Why: the top-up posts every clip of the episode; one clip with no quote card must stop the whole run."""
    r = run(*TOPUP, "--post")
    assert r.exit_code == 2 and "E46 clip 1" in r.output and "--allow-missing-quote" in r.output
    assert world.fake.tool_calls("create_post") == [] and world.gws.calls == []
