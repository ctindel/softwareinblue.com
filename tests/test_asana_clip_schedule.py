"""asana_clip_schedule: one task per clip on every platform, one clip per weekday, oldest first.

The tests encode WHY: nothing may double-post (a platform already carrying the clip gets no subtask), nothing may
auto-post (everything lands in Needs approval, approved tasks are never touched), personal LinkedIn is never a
target, and a rerun changes nothing. Runs against tests/asana_fakes.FakeAsana. No network.
"""
from __future__ import annotations

import contextlib
import io
from datetime import date, datetime
from pathlib import Path

import pytest

from scripts.podcast_lib import asana_clip_schedule as cs
from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib.asana_client import AsanaClient
from tests.asana_fakes import FakeAsana

TODAY = date(2026, 12, 17)
TOKEN = "PAT-SENTINEL-0123456789abcdef"
LONG = ("In this short clip, Tanya Bragin, VP Product at ClickHouse, joins Chad Tindel and Steve Mayzak to discuss "
        "{d}.\n\nView the full episode here:\n\nhttps://youtu.be/AAAA\n\nSubscribe to us on your favorite social media "
        "platforms to get notified about new episodes!\n\nOur website: https://softwareinblue.com")


def clip(ep: int, n: int, seconds: float = 60, mb: float = 20, v90: float | None = None,
         v140: float | None = None) -> cs.Clip:
    mk = lambda suffix, sec: cs.ClipFile(f"SIB_E{ep}_clip{n}V{suffix}.mp4", sec, 10)  # noqa: E731
    return cs.Clip(ep, n, cs.ClipFile(f"SIB_E{ep}_clip{n}V.mp4", seconds, mb),
                   mk("_90s", v90) if v90 else None, mk("_140s", v140) if v140 else None)


# ---- file choice: the owner's per-platform rule -----------------------------------

def test_x_prefers_the_140s_cut_then_90s_then_full_clip_only_if_short_enough():
    assert cs.choose_file("x", clip(1, 1, 200, v90=80, v140=130))[0].name.endswith("_140s.mp4")
    assert cs.choose_file("x", clip(1, 1, 200, v90=80))[0].name.endswith("_90s.mp4")
    assert cs.choose_file("x", clip(1, 1, 120))[0].name == "SIB_E1_clip1V.mp4"
    f, why = cs.choose_file("x", clip(1, 1, 200))
    assert f is None and "INELIGIBLE" in why


def test_facebook_uses_the_90s_cut_else_full_clip_only_up_to_90_seconds():
    assert cs.choose_file("facebook", clip(1, 1, 200, v90=80, v140=130))[0].name.endswith("_90s.mp4")
    assert cs.choose_file("facebook", clip(1, 1, 89))[0].name == "SIB_E1_clip1V.mp4"
    assert cs.choose_file("facebook", clip(1, 1, 120))[0] is None


def test_youtube_linkedin_instagram_use_the_full_clip_and_instagram_refuses_over_300_mb():
    c = clip(1, 1, 200, mb=100, v90=80, v140=130)
    for p in ("youtube", "linkedin_page", "instagram"):
        assert cs.choose_file(p, c)[0] is c.v
    assert cs.choose_file("instagram", clip(1, 1, 60, mb=301))[0] is None      # no _90s cut to fall back on


def test_instagram_falls_back_to_the_90s_cut_when_the_full_clip_is_over_300_mb_or_900_s():
    """Owner rule: the full V file is preferred, but Instagram rejects it over 300 MB, so the _90s cut is used
    instead and named in the notes; if that is also too big or missing, no subtask (never a file Instagram refuses)."""
    big = clip(1, 1, 200, mb=557, v90=85)
    f, why = cs.choose_file("instagram", big)
    assert f is big.v90 and "_90s" in why
    long_clip = clip(1, 2, 1000, mb=100, v90=85)
    assert cs.choose_file("instagram", long_clip)[0] is long_clip.v90         # over 900 s
    assert cs.choose_file("instagram", clip(1, 3, 200, mb=100, v90=85))[0].name == "SIB_E1_clip3V.mp4"
    huge90 = clip(1, 4, 200, mb=557, v90=85)
    huge90.v90 = cs.ClipFile(huge90.v90.name, 85, 301)
    f, why = cs.choose_file("instagram", huge90)
    assert f is None and "INELIGIBLE" in why


# ---- dates ----------------------------------------------------------------------

def test_weekday_slots_one_per_business_day_skipping_weekends_holidays_and_taken_days():
    got = cs.weekday_slots(6, date(2026, 12, 18), {date(2026, 12, 22)})
    assert got == [date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 23), date(2026, 12, 24),
                   date(2026, 12, 28), date(2026, 12, 29)]       # 12-25 is Christmas, 12-22 is taken
    assert all(d.weekday() < 5 for d in got) and len(set(got)) == 6


def test_federal_holidays_move_to_the_observed_weekday():
    h = cs.us_federal_holidays(2027)
    assert date(2027, 12, 24) in h           # Christmas 2027 is a Saturday: observed Friday
    assert date(2027, 7, 5) in h             # July 4 2027 is a Sunday: observed Monday
    assert date(2027, 1, 18) in h and date(2027, 11, 25) in h   # MLK, Thanksgiving


# ---- evidence -------------------------------------------------------------------

def copy_with(**va) -> cs.Copy:
    return cs.Copy(guest="Tanya Bragin", title="VP", description="why the platform team owns the roadmap now",
                   long_text=LONG.format(d="x"), va=va)


def test_a_recorded_url_means_posted_and_a_missing_record_means_verify_not_assume():
    ev = cs.detect(clip(1, 1), copy_with(yt_clip="https://youtu.be/abc", li="https://www.linkedin.com/feed/update/urn:li:activity:1"),
                   [], [], {})
    assert ev["youtube"].state == "posted" and ev["linkedin_page"].state == "posted"
    ev = cs.detect(clip(1, 1), copy_with(), [], [], {})
    assert ev["youtube"].state == "verify" and ev["linkedin_page"].state == "verify"
    assert ev["x"].state == "none" and ev["instagram"].state == "none"


def test_an_admin_feed_link_is_not_proof_of_a_linkedin_post():
    ev = cs.detect(clip(1, 1), copy_with(li="https://www.linkedin.com/company/71968277/admin/feed/posts/"), [], [], {})
    assert ev["linkedin_page"].state == "verify"


def test_x_text_without_a_url_is_verify_and_a_status_url_is_posted():
    c = copy_with(other="https://twitter.com/softwareinblue/status/1752407392547967240")
    assert cs.detect(clip(1, 1), c, [], [], {})["x"].state == "posted"
    c = copy_with()
    c.x_text = "drafted by the VA"
    assert cs.detect(clip(1, 1), c, [], [], {})["x"].state == "verify"


def test_buffer_post_with_the_clips_own_words_is_posted_but_the_shared_footer_is_not_a_match():
    post = {"id": "p1", "channelService": "instagram", "status": "sent", "dueAt": "2026-12-14T18:00:00Z",
            "text": LONG.format(d="how a different clip topic about hiring went")}
    c = copy_with()
    assert cs.detect(clip(1, 1), c, [], [post], {})["instagram"].state == "none"   # same footer, other clip
    post["text"] = LONG.format(d=c.description)
    assert cs.detect(clip(1, 1), c, [], [post], {})["instagram"].state == "posted"


# ---- sources --------------------------------------------------------------------

def test_inventory_listing_a_clip_twice_is_one_clip_and_manifest_clip1V_is_clip_1(tmp_path):
    inv = tmp_path / "inv.csv"
    row = "46,1,/v/SIB_E46_clip1V.mp4,62.2,21.5,N,N,N,1080x1920,,\n"
    inv.write_text("episode,clip,file_path,duration_s,size_MB,over_90s,over_140s,over_300MB,resolution,master_path,"
                   "transcript_path\n" + row + row)
    assert list(cs.read_inventory(inv)) == [(46, 1)]
    assert round(cs.read_inventory(inv)[(46, 1)].mb, 1) == 22.5      # 21.5 MiB: Maggie's 300 MB limit is decimal
    man = tmp_path / "Episode37" / "short"
    man.mkdir(parents=True)
    (man / "manifest.csv").write_text("clip,file,variant,start,end,duration,size_MB,first_sentence,last_sentence,notes\n"
                                      "clip1V,SIB_E37_clip1V_90s.mp4,90s,0,80,80.5,70,a,b,\n")
    assert list(cs.read_variants(tmp_path, [37])) == [(37, 1)]


def test_a_short_cut_for_a_clip_missing_from_the_inventory_is_refused():
    with pytest.raises(cs.ScheduleError, match="E9 c9"):
        cs.build_clips({}, {(9, 9): {"90s": (cs.ClipFile("x", 80, 1), "")}})


def test_va_2024_rows_without_description_or_guest_are_read_from_the_post_text_and_a_stray_quote_dropped():
    row = [""] * 15
    row[0], row[1] = "29", "1"
    row[8] = LONG.format(d="why there is no built-in UI").replace("clip, Tanya", "clip from Episode 29, Tanya") + '"'
    got = cs.parse_va({"2024": [["h"], row]})[(29, 1)]
    assert got.guest == "Tanya Bragin" and got.title == "VP Product at ClickHouse"
    assert got.description == "why there is no built-in UI" and not got.long_text.endswith('"')
    assert got.full_url == "https://youtu.be/AAAA"


# ---- end to end against the fake ---------------------------------------------------

def add(fake: FakeAsana, key: str, name: str, section: str | None, *, due: str | None = None,
        parent: str | None = None, notes: str = "") -> dict:
    gid = fake.new_gid()
    sec = next((s for s in fake.sections.values() if s["name"] == section), None)
    fake.tasks[gid] = {"gid": gid, "name": name, "notes": f"[sib-key: {key}]\n{notes}", "completed": False,
                       "due_at": due, "parent": parent,
                       "memberships": [{"project": {"gid": at.PROJECT_GID}, "section": {"gid": sec["gid"]} if sec else None}]
                       if parent is None else []}
    return fake.tasks[gid]


BACKFILL_NOTES = ("Episode 35 clip 1: Santona Tuli, Head of Data at Upsolver\nClip description: how she uses OKRs "
                  "at a research lab.\nFull episode: https://youtu.be/BBBB\nScheduled Mon/Wed rule: (backfill)\n\n"
                  "=== POSTING INFO (added 2026-12-14, backfill) ===\nWhere to post: X (V)\n\n"
                  "--- X: @softwareinblue (vertical only) ---\nAccount: Buffer account B\nFile: SIB_E35_clip1V.mp4 "
                  "(vertical, 228 s, 557 MB)\nStatus: not posted.\nText (redrafted):\n<<<\nOwner approved X copy.\n>>>\n"
                  "=== END POSTING INFO ===")


@pytest.fixture
def world(tmp_path):
    fake = FakeAsana()
    for name in ("Episodes", "Needs approval", "Scheduled", "Posted"):
        gid = fake.new_gid()
        fake.sections[gid] = {"gid": gid, "name": name}
    # kept-date clip, Needs approval, with a personal-LinkedIn subtask the owner has not decided on
    c14 = add(fake, "ep42/clip14", "Post Episode 42 clip 14", "Needs approval", due="2026-12-21T12:00:00.000Z",
              notes="Episode 42 clip 14: Tanya Bragin, VP\nClip description: mcp.\nFull episode: https://youtu.be/AAAA\n"
                    "Scheduled Mon/Wed rule: 2026-12-21T07:00:00-05:00 (x)\n")
    for slug in ("yt-v", "li-me-v", "verify"):
        add(fake, f"ep42/clip14/{slug}", slug, None, due="2027-01-06T12:00:00.000Z", parent=c14["gid"])
    # approved clip: must never be touched
    c13 = add(fake, "ep42/clip13", "Post Episode 42 clip 13", "Scheduled", due="2026-12-15T12:00:00.000Z",
              notes="Episode 42 clip 13: Tanya Bragin, VP\nClip description: other.\nFull episode: https://youtu.be/AAAA\n")
    add(fake, "ep42/clip13/verify", "v", None, due="2026-12-15T12:00:00.000Z", parent=c13["gid"])
    add(fake, "ep35/clip1", "Post Episode 35 clip 1", "Needs approval", notes=BACKFILL_NOTES)
    clips = [clip(29, 1, 100, v90=80, v140=95), clip(35, 1, 228, 557, v90=85, v140=136), clip(50, 1, 62),
             clip(42, 13, 90), clip(42, 14, 142, 244, v90=85, v140=130)]
    row = [""] * 15
    row[0], row[1], row[7], row[8] = "29", "1", "why there is no UI", LONG.format(d="why there is no UI")
    row[6], row[11], row[13] = "https://youtu.be/yt1", "https://www.linkedin.com/feed/update/urn:li:activity:7", \
        "https://twitter.com/softwareinblue/status/175240739254796724"
    copies = cs.parse_va({"2024": [["h"], row]})
    copies[(35, 1)] = cs.Copy(guest="Santona Tuli", title="Head of Data at Upsolver", description="how she uses OKRs at a research lab",
                              long_text=LONG.format(d="how she uses OKRs at a research lab"), x_text="vax",
                              va={"yt_clip": "https://youtu.be/y35"})
    sources = cs.Sources(clips, copies, [], [], lambda ep: cs.Copy(guest="Pat Guest", title="CEO", full_url="https://youtu.be/CCCC"))
    return fake, sources


def run(world, tmp_path, *, apply: bool, extra: tuple[str, ...] = (), today: date = TODAY):
    fake, sources = world
    client = AsanaClient(TOKEN, writes_enabled=apply, transport=fake.transport(),
                         log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    out, err = io.StringIO(), io.StringIO()
    argv = ["schedule-clips", "--start", "2026-12-18", "--keep-dates", "42:11-20", *extra] + (["--apply"] if apply else [])
    with contextlib.redirect_stderr(err):
        code = at.main(argv, client=client, sources=sources, today=today, out=out)
    client.close()
    assert code == 0, err.getvalue() + out.getvalue()
    return out.getvalue()


def by_key(fake: FakeAsana) -> dict[str, dict]:
    return {at.marker_key(t["notes"]): t for t in fake.tasks.values()}


def test_dry_run_writes_nothing(world, tmp_path):
    out = run(world, tmp_path, apply=False)
    assert "DRY RUN" in out and not world[0].writes()


def test_apply_creates_dated_tasks_in_needs_approval_without_double_post_or_personal_linkedin(world, tmp_path):
    fake, _ = world
    run(world, tmp_path, apply=True)
    tasks = by_key(fake)
    sec = {s["gid"]: s["name"] for s in fake.sections.values()}
    section = lambda t: sec[t["memberships"][0]["section"]["gid"]]  # noqa: E731
    subs = lambda key: sorted(at.marker_key(t["notes"]).split("/")[-1] for t in fake.tasks.values()  # noqa: E731
                              if t["parent"] == tasks[key]["gid"])
    # E29 clip 1: YouTube, LinkedIn and X are recorded as posted, so only Instagram and Facebook remain
    assert subs("ep29/clip1") == ["drive", "fb-v", "ig-v", "verify"]
    assert section(tasks["ep29/clip1"]) == "Needs approval"
    # E50 clip 1 has no record anywhere: YouTube and LinkedIn are created but flagged, never assumed
    assert subs("ep50/clip1") == ["drive", "fb-v", "ig-v", "li-co-v", "verify", "x-v", "yt-h", "yt-v", "yt-verify"]
    # a clip with no YouTube subtask (already posted there) needs no yt-verify; one with yt-v gets it, last
    assert "yt-verify" not in subs("ep29/clip1") and "yt-verify" in subs("ep42/clip14")
    flagged = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep50/clip1/yt-v")
    assert cs.VERIFY_FLAG in flagged["notes"]
    assert "check Studio first" in tasks["ep50/clip1"]["notes"]          # Maggie hands that item to the owner
    # nowhere is a personal LinkedIn subtask created
    new_keys = [at.marker_key(t["notes"]) for t in fake.tasks.values()]
    assert not [k for k in new_keys if k.startswith(("ep29", "ep35", "ep50")) and "li-me" in k]
    # the backfill task keeps its owner-approved X text and gets the 140s cut for X, the 90s cut for Facebook
    n35 = tasks["ep35/clip1"]["notes"]
    assert "Owner approved X copy." in n35 and "SIB_E35_clip1V_140s.mp4" in n35 and "SIB_E35_clip1V_90s.mp4" in n35
    assert "(backfill)" not in n35.split("=== POSTING INFO")[0]
    assert "Instagram" in n35 and "SIB_E35_clip1V_90s.mp4" in n35        # 557 MB full clip: the _90s cut goes to Instagram
    assert "ig-v" in subs("ep35/clip1")


def test_one_clip_per_weekday_oldest_first_and_kept_dates_are_not_clashed_with(world, tmp_path):
    fake, _ = world
    run(world, tmp_path, apply=True)
    tasks = by_key(fake)
    day = lambda k: datetime.fromisoformat(tasks[k]["due_at"].replace("Z", "+00:00")).astimezone(at.SHOW_ZONE).date()  # noqa: E731
    new = [day(k) for k in ("ep29/clip1", "ep35/clip1", "ep50/clip1")]
    assert new == [date(2026, 12, 18), date(2026, 12, 22), date(2026, 12, 23)]   # 12-21 is E42 clip 14's
    assert day("ep42/clip14") == date(2026, 12, 21)
    assert all(d.weekday() < 5 for d in new) and len(set(new)) == 3
    # every subtask of a new task carries the parent's due instant
    for k in ("ep29/clip1", "ep50/clip1"):
        assert {t["due_at"] for t in fake.tasks.values() if t["parent"] == tasks[k]["gid"]} == {tasks[k]["due_at"]}


def test_approved_task_is_never_touched_and_personal_linkedin_subtask_is_left_alone(world, tmp_path):
    fake, _ = world
    before = {g: dict(t) for g, t in fake.tasks.items()}
    run(world, tmp_path, apply=True)
    c13 = by_key(fake)["ep42/clip13"]["gid"]
    touched = [r for r in fake.writes() if r[1].endswith(f"/{c13}") or f"/{c13}/" in r[1]]
    assert not touched
    assert fake.tasks[c13] == before[c13]
    c14 = by_key(fake)["ep42/clip14"]
    li_me = next(t for t in fake.tasks.values() if at.marker_key(t["notes"]) == "ep42/clip14/li-me-v")
    assert li_me == before[li_me["gid"]]                      # not deleted, edited or completed
    assert c14["due_at"] == "2026-12-21T12:00:00.000Z"        # kept-date clips keep their date
    # the kept clip got only the platforms it lacked, from the right files
    keys = {at.marker_key(t["notes"]) for t in fake.tasks.values() if t["parent"] == c14["gid"]}
    assert {"ep42/clip14/x-v", "ep42/clip14/ig-v", "ep42/clip14/fb-v"} <= keys
    assert "ep42/clip14/li-co-v" not in keys                  # its own YouTube/LinkedIn handling is not ours
    assert "SIB_E42_clip14V_140s.mp4" in c14["notes"]


def test_rerun_after_apply_changes_nothing(world, tmp_path):
    fake, _ = world
    run(world, tmp_path, apply=True)
    n = len(fake.writes())
    out = run(world, tmp_path, apply=True)
    assert len(fake.writes()) == n, "second apply wrote again"
    assert "created 0, updated 0" in out


def test_verify_accepts_a_v_only_clip_without_the_platforms_that_were_already_posted(world, tmp_path):
    fake, _ = world
    run(world, tmp_path, apply=True)
    client = AsanaClient(TOKEN, transport=fake.transport(), log_path=tmp_path / "w.jsonl", sleep=lambda s: None)
    remote = at.load_remote(client)
    problems = at.verify_problems(remote, "ep29/clip1")
    assert not any("yt-v" in p or "li-co-v" in p or "li-me" in p for p in problems)   # no subtask, so not required
    assert any("ig-v" in p and "not complete" in p for p in problems)                 # the ones that exist are
    legacy = at.verify_problems(remote, "ep42/clip14")
    assert any("li-co-h" in p and "missing" in p for p in legacy)                          # legacy tasks keep the whole-set rule (personal LinkedIn is no longer a clip target)
    client.close()


def test_record_url_knows_the_new_platform_hosts():
    assert at.check_url("https://x.com/softwareinblue/status/1", at.CLIP_BY_SLUG["x-v"].hosts)
    with pytest.raises(at.TrackingError):
        at.check_url("https://example.com/x", at.CLIP_BY_SLUG["ig-v"].hosts)


def test_an_approved_clip_not_named_in_keep_dates_still_holds_its_day(world, tmp_path):
    fake, sources = world
    add(fake, "ep60/clip1", "Post Episode 60 clip 1", "Scheduled", due="2026-12-18T12:00:00.000Z",
        notes="Episode 60 clip 1: A Guest, CEO\n")
    sources.clips.append(clip(60, 1))
    run(world, tmp_path, apply=True)
    tasks = by_key(fake)
    assert tasks["ep60/clip1"]["due_at"] == "2026-12-18T12:00:00.000Z"
    assert tasks["ep29/clip1"]["due_at"] != "2026-12-18T12:00:00.000Z"     # no same-day clash with the approved one


# ---- E33 and E34 go after the current last date; one clash is moved to the next free weekday ------------------

def day_of(task: dict) -> date:
    return datetime.fromisoformat(task["due_at"].replace("Z", "+00:00")).astimezone(at.SHOW_ZONE).date()


def test_last_episodes_are_scheduled_after_every_other_clip(world, tmp_path):
    """Why: E33 and E34 were added later than the rest. By episode order they would take the early days and push
    clips that are already planned; the owner wants them after the current last date."""
    fake, sources = world
    sources.clips.insert(0, clip(33, 1, 60))
    sources.clips.insert(1, clip(34, 1, 60))
    run(world, tmp_path, apply=True, extra=("--last-episodes", "33,34"))
    tasks = by_key(fake)
    others = [day_of(tasks[k]) for k in ("ep29/clip1", "ep35/clip1", "ep50/clip1")]
    last = [day_of(tasks["ep33/clip1"]), day_of(tasks["ep34/clip1"])]
    assert min(last) > max(others) and last[0] < last[1] and all(d.weekday() < 5 for d in last)


def test_without_last_episodes_the_order_is_by_episode(world, tmp_path):
    fake, sources = world
    sources.clips.insert(0, clip(33, 1, 60))
    run(world, tmp_path, apply=True)
    tasks = by_key(fake)
    assert day_of(tasks["ep33/clip1"]) < day_of(tasks["ep35/clip1"])


def test_a_reslotted_clip_takes_the_next_free_weekday_after_its_own_date_and_the_others_flow_around_it(world, tmp_path):
    """Why: ep30 clip 3 sits on a day another clip also holds. Only that clip moves, to the next free weekday after
    its current date; no other kept date is disturbed and no two clips share a day."""
    fake, sources = world
    sources.clips.insert(0, clip(30, 3, 60))
    add(fake, "ep30/clip3", "Post Episode 30 clip 3", "Needs approval", due="2026-12-21T12:00:00.000Z",
        notes="Episode 30 clip 3: Earl Mitchell, SVP\nClip description: bets.\nFull episode: https://youtu.be/AAAA\n")
    run(world, tmp_path, apply=True, extra=("--reslot", "30:3"))
    tasks = by_key(fake)
    days = {k: day_of(t) for k, t in tasks.items() if k.count("/") == 1}
    assert days["ep42/clip14"] == date(2026, 12, 21)                 # the kept clip stays
    assert days["ep30/clip3"] == date(2026, 12, 22)                  # next free weekday after 12-21
    assert len(set(days.values())) == len(days)                      # one clip per day


def test_a_reslot_of_a_clip_with_no_task_or_date_is_refused(world, tmp_path):
    with pytest.raises(AssertionError, match="reslot"):
        run(world, tmp_path, apply=False, extra=("--reslot", "30:3"))


def test_a_reslot_of_an_approved_clip_is_refused_and_nothing_is_written(world, tmp_path):
    """Why: an approved (Scheduled) task is the owner's; this tool never moves it, even when asked."""
    fake, sources = world
    sources.clips.insert(0, clip(30, 3, 60))
    add(fake, "ep30/clip3", "Post Episode 30 clip 3", "Scheduled", due="2026-12-21T12:00:00.000Z",
        notes="Episode 30 clip 3: Earl Mitchell, SVP\nClip description: bets.\nFull episode: https://youtu.be/AAAA\n")
    with pytest.raises(AssertionError, match="approved or scheduled"):
        run(world, tmp_path, apply=True, extra=("--reslot", "30:3"))
    assert not fake.writes()


# ---- review round 1 -----------------------------------------------------------------------------------------------

def test_a_rerun_on_a_later_day_changes_nothing(world, tmp_path):
    """Why: the POSTING INFO header said "updated <today>", so every rerun on another day rewrote every task's notes."""
    fake, _ = world
    run(world, tmp_path, apply=True)
    n = len(fake.writes())
    run(world, tmp_path, apply=True, today=date(2026, 12, 18))
    assert len(fake.writes()) == n


def test_reslot_run_twice_moves_the_clip_once(world, tmp_path):
    """Why: the second run must not read the date the first run wrote as a new clash and move the clip again."""
    fake, sources = world
    sources.clips.insert(0, clip(30, 3, 60))
    add(fake, "ep30/clip3", "Post Episode 30 clip 3", "Needs approval", due="2026-12-21T12:00:00.000Z",
        notes="Episode 30 clip 3: Earl Mitchell, SVP\nClip description: bets.\nFull episode: https://youtu.be/AAAA\n")
    run(world, tmp_path, apply=True, extra=("--reslot", "30:3"))
    first = day_of(by_key(fake)["ep30/clip3"])
    n = len(fake.writes())
    run(world, tmp_path, apply=True, extra=("--reslot", "30:3"))
    assert day_of(by_key(fake)["ep30/clip3"]) == first and len(fake.writes()) == n


def test_a_reslot_clip_that_is_also_kept_gets_one_consistent_date(world, tmp_path):
    fake, sources = world
    run(world, tmp_path, apply=True, extra=("--reslot", "42:14"))
    tasks = by_key(fake)
    parent = tasks["ep42/clip14"]
    kids = [t for t in fake.tasks.values() if t["parent"] == parent["gid"]
            and at.marker_key(t["notes"]).split("/")[-1] in ("yt-v", "verify")]     # li-me-v is not ours: left as is
    assert kids and {t["due_at"] for t in kids} == {parent["due_at"]}


def test_schedule_clips_creates_yt_verify_last_and_a_rerun_creates_nothing(world, tmp_path):
    """Why: the YouTube clip is done only when public; yt-verify is the final subtask and is never duplicated."""
    fake, _ = world
    run(world, tmp_path, apply=True)
    order = [at.marker_key(b["data"]["notes"].split("\n")[0] and b["data"]["notes"]).split("/")[-1]
             for m, p, b in fake.writes() if m == "POST" and p.endswith("/subtasks")
             and "[sib-key: ep50/clip1/" in b["data"]["notes"]]
    assert order[-1] == "yt-verify" and order[-2] == "verify"
    n = len(fake.writes())
    run(world, tmp_path, apply=True)
    assert len(fake.writes()) == n


def test_a_linkedin_post_on_another_channel_does_not_mark_the_company_page_as_posted():
    """Why: a post on the personal profile is not a post on the company page; skipping the company subtask would
    lose it, and the company page is the only LinkedIn target."""
    c = copy_with()
    post = {"id": "p1", "channelService": "linkedin", "status": "sent", "dueAt": "2026-12-14T18:00:00Z",
            "text": LONG.format(d=c.description), "channelId": "profile-1"}
    assert cs.detect(clip(1, 1), c, [dict(post, _channelKey="linkedin_profile")], [], {})["linkedin_page"].state != "posted"
    assert cs.detect(clip(1, 1), c, [dict(post, _channelKey="linkedin_page")], [], {})["linkedin_page"].state == "posted"
    assert cs.detect(clip(1, 1), c, [post], [], {})["linkedin_page"].state == "posted"   # untagged: by service, as before


def test_tag_posts_names_the_channel_each_post_went_to():
    from scripts.podcast_lib import buffer_client as bcl
    page = bcl.Channel("c-page", "softwareinblue", "softwareinblue", "linkedin", "page", False, False)
    prof = bcl.Channel("c-prof", "someone", "Someone", "linkedin", "profile", False, False)
    posts = [{"id": 1, "channelId": "c-page"}, {"id": 2, "channelId": "c-prof"}, {"id": 3, "channelId": "other"}]
    cs.tag_posts(posts, [page, prof])
    # a post on a channel of the account that is no target (the personal profile, or one whose name changed) can
    # never match a target; only a channel the account does not list stays untagged
    assert [p.get("_channelKey") for p in posts] == ["linkedin_page", cs.NOT_A_TARGET, None]


def test_a_post_on_a_known_channel_that_is_no_target_never_marks_a_platform_posted():
    c = copy_with()
    post = {"id": "p1", "channelService": "linkedin", "status": "sent", "dueAt": "2026-12-14T18:00:00Z",
            "text": LONG.format(d=c.description), "_channelKey": cs.NOT_A_TARGET}
    assert cs.detect(clip(1, 1), c, [post], [], {})["linkedin_page"].state != "posted"


def test_a_run_where_every_clip_is_kept_does_not_crash(world, tmp_path):
    fake, sources = world
    sources.clips[:] = [clip(42, 14, 142, 244, v90=85, v140=130)]
    assert "Clips: 1" in run(world, tmp_path, apply=False)


def test_two_kept_clips_on_one_day_are_reported_as_a_clash(world, tmp_path):
    """Why: kept dates are never moved, so the tool cannot fix a shared day; it must say so (and --reslot can)."""
    fake, sources = world
    sources.clips.append(clip(42, 15, 60))
    add(fake, "ep42/clip15", "Post Episode 42 clip 15", "Needs approval", due="2026-12-21T12:00:00.000Z",
        notes="Episode 42 clip 15: Tanya Bragin, VP\nClip description: x.\nFull episode: https://youtu.be/AAAA\n")
    assert "CLASH 2026-12-21" in run(world, tmp_path, apply=False)


@pytest.mark.parametrize("extra", [("--last-episodes", "330"), ("--keep-dates", "99:1-3")])
def test_an_episode_with_no_clips_in_an_option_is_refused(world, tmp_path, extra):
    with pytest.raises(AssertionError, match="no clips"):
        run(world, tmp_path, apply=False, extra=extra)


def test_text_the_owner_added_after_the_posting_info_block_survives_a_rerun(world, tmp_path):
    fake, _ = world
    run(world, tmp_path, apply=True)
    t = by_key(fake)["ep29/clip1"]
    t["notes"] = t["notes"].rstrip() + "\n\nOwner: approved for Tuesday.\n"
    run(world, tmp_path, apply=True)
    assert "Owner: approved for Tuesday." in by_key(fake)["ep29/clip1"]["notes"]
    n = len(fake.writes())
    run(world, tmp_path, apply=True)
    assert len(fake.writes()) == n and by_key(fake)["ep29/clip1"]["notes"].count("Owner: approved") == 1


def test_a_buffer_history_longer_than_the_page_limit_is_refused_not_cut_short():
    pages = iter([{"edges": [{"node": {"id": i}}], "pageInfo": {"hasNextPage": True, "endCursor": str(i)}} for i in range(5)])
    with pytest.raises(cs.ScheduleError, match="more than"):
        cs.all_posts(lambda args: next(pages), "org", max_pages=3)


def test_a_reslot_clip_on_a_day_before_start_moves_to_a_day_from_start(world, tmp_path):
    """Why: the schedule starts at --start; a clip left on an earlier day would be a past or unplanned date."""
    fake, sources = world
    sources.clips.insert(0, clip(30, 3, 60))
    add(fake, "ep30/clip3", "Post Episode 30 clip 3", "Needs approval", due="2026-12-17T12:00:00.000Z",
        notes="Episode 30 clip 3: Earl Mitchell, SVP\nClip description: bets.\nFull episode: https://youtu.be/AAAA\n")
    run(world, tmp_path, apply=True, extra=("--reslot", "30:3"))
    assert day_of(by_key(fake)["ep30/clip3"]) >= date(2026, 12, 18)


def test_a_day_shared_only_by_approved_clips_is_not_reported_as_a_clash(world, tmp_path):
    """Why: approved tasks are never moved and --reslot refuses them, so a report that cannot be cleared is noise."""
    fake, sources = world
    sources.clips.append(clip(42, 12, 60))
    add(fake, "ep42/clip12", "Post Episode 42 clip 12", "Scheduled", due="2026-12-15T12:00:00.000Z",
        notes="Episode 42 clip 12: Tanya Bragin, VP\nClip description: x.\nFull episode: https://youtu.be/AAAA\n")
    assert "CLASH" not in run(world, tmp_path, apply=False)    # clip 12 and clip 13 are both approved, both on 12-15


def test_a_channel_of_a_service_with_no_target_spec_stays_untagged():
    """Why: X, Instagram and Facebook posts must still be found by service where no spec names them."""
    from scripts.podcast_lib import buffer_client as bcl
    ig = bcl.Channel("c-ig", "softwareinblue", "softwareinblue", "instagram", "business", False, False)
    posts = [{"id": 1, "channelId": "c-ig"}]
    cs.tag_posts(posts, [ig])
    assert "_channelKey" not in posts[0] or posts[0]["_channelKey"] != cs.NOT_A_TARGET


def test_a_service_whose_spec_could_not_be_evaluated_stays_untagged(monkeypatch):
    """Why: if a spec of a service fails, we cannot tell target from non-target there; tagging the real company page
    as a non-target would hide its posts and the clip would be posted again. Fall back to matching by service."""
    from scripts.podcast_lib import buffer_client as bcl

    def boom(c):
        raise RuntimeError("no profile name configured")
    specs = tuple(bcl.ChannelSpec("linkedin_profile", "LinkedIn profile", "linkedin", "profile", boom)
                  if sp.key == "linkedin_profile" else sp for sp in bcl.CHANNEL_SPECS)
    monkeypatch.setattr(bcl, "CHANNEL_SPECS", specs)
    page = bcl.Channel("c-page", "softwareinblue", "softwareinblue", "linkedin", "page", False, False)
    other = bcl.Channel("c-other", "someone", "Someone", "linkedin", "profile", False, False)
    posts = [{"id": 1, "channelId": "c-page"}, {"id": 2, "channelId": "c-other"}]
    cs.tag_posts(posts, [page, other])
    assert posts[0]["_channelKey"] == "linkedin_page"
    assert "_channelKey" not in posts[1]


def test_manifest_url_and_evidence_lines_in_existing_notes_are_kept_once_across_reruns(world, tmp_path):
    """Why: schedule-clips copies everything outside its POSTING INFO block into the new notes, so apply must not
    also re-append the manifest, URL and Evidence lines it keeps for other tools (a second manifest block makes
    every later run refuse the task)."""
    fake, _ = world
    t = by_key(fake)["ep35/clip1"]
    t["notes"] = (t["notes"].rstrip() + "\n<sib-manifest v1>\nfiles: a\n</sib-manifest>\n"
                  "URL: https://youtu.be/y35\nEvidence: checked in Studio\n")
    run(world, tmp_path, apply=True)
    run(world, tmp_path, apply=True)
    n = len(fake.writes())
    run(world, tmp_path, apply=True)
    notes = by_key(fake)["ep35/clip1"]["notes"]
    assert len(fake.writes()) == n, "a rerun rewrote the task again"
    assert notes.count("<sib-manifest v1>") == 1
    assert notes.count("URL: https://youtu.be/y35") == 1 and notes.count("Evidence: checked in Studio") == 1
    assert notes.count("=== POSTING INFO") == 1


@pytest.mark.quote_gate
def test_schedule_clips_refuses_every_clip_without_a_quote_and_lists_them(world, tmp_path, monkeypatch):
    """Why: scheduling is the last point before a post; the legacy clips with no quote must be listed, not skipped."""
    monkeypatch.setattr(at, "REPO_ROOT", tmp_path / "empty-repo")
    fake, sources = world
    client = AsanaClient(TOKEN, writes_enabled=True, transport=fake.transport(), log_path=tmp_path / "w.jsonl",
                         sleep=lambda s: None)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = at.main(["schedule-clips", "--start", "2026-12-18", "--apply"], client=client, sources=sources,
                       today=TODAY, out=io.StringIO())
    assert code == 1 and "E29 clip 1" in err.getvalue() and "E42 clip 14" in err.getvalue()
    assert not fake.writes()


def test_schedule_clips_creates_both_youtube_subtasks_before_yt_verify(world, tmp_path):
    """Why: yt-verify closes only when BOTH the V and the H video exist and are complete."""
    fake, _ = world
    run(world, tmp_path, apply=True)
    tasks = by_key(fake)
    assert "ep50/clip1/yt-h" in tasks and "ep42/clip14/yt-h" in tasks     # new clip, and one that only had yt-v
    order = [at.marker_key(b["data"]["notes"]).split("/")[-1] for m, p, b in fake.writes()
             if m == "POST" and p.endswith("/subtasks") and "[sib-key: ep50/clip1/" in b["data"]["notes"]]
    assert order.index("yt-h") < order.index("yt-verify") == len(order) - 1
