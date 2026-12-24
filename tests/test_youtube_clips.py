"""Clip uploads to YouTube Studio: path guard, ledger, plan and the upload-clip flow.

No browser, no network, no git remote: the Studio engine, the login check and the manifest reader are replaced
by fakes. A test that reaches a real browser fails because _open_context is made to raise in the fixture.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import clip_manifest, human_gate, outbound
from scripts.podcast_lib import youtube_clips as clips
from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.asana_client import AsanaClient, AsanaError
from tests.asana_fakes import FakeAsana
from tests.thumbs import png_bytes

ET = ZoneInfo("America/New_York")
CHANNEL = "UC8qfPUKO_rPmtvuB4nV87rg"
MIB = 1024 * 1024
ASANA_SENTINEL = "PAT-SENTINEL-0123456789abcdef"
TEXT = ("In this short clip, Tanya Bragin, VP of Product and Marketing at ClickHouse, joins Chad Tindel and "
        "Steve Mayzak to discuss the ClickHouse MCP server.\n\nView the full episode here:\n\n"
        "https://youtu.be/OTHbF9IeQnw\n\nSubscribe to us on your favorite social media platforms to get notified "
        "about new episodes!\n\nOur website: https://softwareinblue.com")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _file_entry(ep: int, n: int, key: str, root: Path | None, ext: str = "mp4") -> dict:
    name = f"SIB_E{ep}_clip{n}{key}.{ext}"
    data = (f"{ep}-{n}-{key}-".encode() * 200_000)[:MIB + 16]
    if root is not None:
        d = root / f"Episode{ep}"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data)
    w, h = (1080, 1920) if key == "V" else (1920, 1080)
    return {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "duration_s": 141.9,
            "width": w, "height": h}


def make_manifest(ep: int = 42, numbers=(14,), root: Path | None = None) -> dict:
    out = []
    for n in numbers:
        out.append({"clip": n, "title": f"Clip {n} title", "description": f"clip {n} description",
                    "post_date": None, "thumbnail": None,
                    "copy": {"youtube": {"title": f"Episode {ep} | Clip {n} | Tanya Bragin | VP of Product and "
                                                  f"Marketing at ClickHouse", "text": TEXT},
                             "linkedin_page": {"text": TEXT}, "x": {"text": "A short clip."},
                             "instagram": {"text": TEXT}, "facebook": {"text": TEXT}},
                    "files": {"V": _file_entry(ep, n, "V", root), "H": _file_entry(ep, n, "H", root)}})
    m = {"schema": "sib-clips-manifest", "version": 1, "episode": ep, "guest": "Tanya Bragin",
         "guest_title": "VP of Product and Marketing at ClickHouse", "youtube_full": "https://youtu.be/OTHbF9IeQnw",
         "clips": out}
    clip_manifest.validate(m)  # the fixture is a real manifest, not a lookalike
    return m


def write_known(cfg: Path, data: dict, mode: int = 0o600) -> Path:
    cfg.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg, 0o700)
    path = cfg / "known-videos.json"
    path.write_text(json.dumps(data))
    os.chmod(path, mode)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A clip root with E42 clip 14 files, a thumbnail tree, a private config dir, and fakes for every outward call."""
    root = tmp_path / "media" / "Software_in_Blue"
    root.mkdir(parents=True)
    manifest = make_manifest(42, (14,), root)
    repo = tmp_path / "repo"
    card = repo / "hugosite/static/img/episode/Episode42/Clip14/d2"
    card.mkdir(parents=True)
    (card / "short-tiktok-1080x1920-blue.png").write_bytes(png_bytes(1080, 1920, 500))
    (card / "thumbnail-youtube-1920x1080-blue.png").write_bytes(png_bytes(1920, 1080, 600))
    cfg = tmp_path / "cfg" / "sib-youtube"
    monkeypatch.setattr(ys, "CONFIG_ROOT", cfg)
    monkeypatch.setattr(clips, "CONFIG_ROOT", cfg)
    monkeypatch.setattr(ys, "REPO_ROOT", repo)
    monkeypatch.setattr(clips, "REPO_ROOT", repo)
    monkeypatch.setenv("SIB_CLIP_ROOTS", str(root))
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", CHANNEL)
    monkeypatch.delenv("SIB_YOUTUBE_HEADED", raising=False)
    write_known(cfg, {})
    monkeypatch.setattr(clips, "read_manifests", lambda repo=None: [manifest])
    monkeypatch.setattr(ys, "load_nonsecret_env", lambda path: None)

    def no_browser(**kw):
        raise AssertionError("a browser was opened")
    monkeypatch.setattr(ys, "_open_context", no_browser)

    calls = {"login": 0, "upload": [], "awake": [], "gate": []}

    def check_login(channel=None, *, launch=None):
        calls["login"] += 1
        return env.login_code

    def upload_video(spec, *, launch=None, headed=False):
        calls["upload"].append(spec)
        calls["ledger_at_upload"] = clips.Ledger().entries()
        if env.upload_hook:
            return env.upload_hook(spec)
        if spec.on_video_id:
            spec.on_video_id("AAAAAAAAAAA")
        return ys.UploadResult(video_id="AAAAAAAAAAA")
    monkeypatch.setattr(ys, "check_login", check_login)
    monkeypatch.setattr(ys, "upload_video", upload_video)

    class Awake:
        def __enter__(self):
            calls["awake"].append("enter")

        def __exit__(self, *exc):
            calls["awake"].append("exit")
            return False
    monkeypatch.setattr(clips, "keep_awake", lambda: Awake())

    def gate(action):
        calls["gate"].append(action)
        if env.gate_refuses:
            raise human_gate.HumanGateError("no person at the terminal")
    monkeypatch.setattr(outbound, "require_approval", gate)

    # Asana: always a fake (never the network). Tests flip env.asana_down, or seed tasks with seed_asana().
    fake = FakeAsana()

    def asana_session(writes):
        if env.asana_down:
            raise AsanaError("fake: Asana unreachable")
        client = AsanaClient(ASANA_SENTINEL, writes_enabled=writes, transport=fake.transport(),
                             log_path=tmp_path / "asana-writes.jsonl", sleep=lambda s: None)
        return client, at.load_remote(client)
    monkeypatch.setattr(clips, "_asana_session", asana_session)

    class Env:
        pass
    env = Env()
    env.asana, env.asana_down = fake, False
    env.root, env.repo, env.cfg, env.manifest, env.calls = root, repo, cfg, manifest, calls
    env.login_code, env.upload_hook, env.gate_refuses = 0, None, False
    env.card_v = card / "short-tiktok-1080x1920-blue.png"
    env.card_h = card / "thumbnail-youtube-1920x1080-blue.png"
    env.future = (datetime.now(ET) + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    return env


def run(env, *extra, orientation="V", schedule=True, thumb=None, clip=14, yes=True):
    argv = ["upload-clip", "--episode", "42", "--clip", str(clip), "--orientation", orientation,
            "--thumbnail", str(thumb or (env.card_v if orientation == "V" else env.card_h))]
    if schedule:
        argv += ["--schedule", env.future.strftime("%Y-%m-%dT%H:%M")]
        if yes:
            argv += ["--yes"]
    return ys.main(argv + list(extra))


# ---------------------------------------------------------------------------
# Path guard: only manifest clip files from an approved root
# ---------------------------------------------------------------------------

def test_a_clip_file_in_an_approved_root_is_accepted(env):
    roots = ys.approved_clip_roots()
    f = env.root / "Episode42" / "SIB_E42_clip14V.mp4"
    assert ys.check_clip_file(f, roots) == f.resolve()


@pytest.mark.parametrize("ext", ["mp4", "m4v", "mov", "MP4"])
def test_the_three_video_extensions_are_accepted(env, ext):
    f = env.root / "Episode42" / f"clip.{ext}"
    f.write_bytes(b"x" * (MIB + 1))
    assert ys.check_clip_file(f, ys.approved_clip_roots()) == f.resolve()


@pytest.mark.parametrize("ext", ["avi", "webm", "txt", "png"])
def test_other_extensions_are_refused(env, ext):
    f = env.root / "Episode42" / f"clip.{ext}"
    f.write_bytes(b"x" * (MIB + 1))
    with pytest.raises(ys.SpecError, match="must be an .mp4, .m4v or .mov"):
        ys.check_clip_file(f, ys.approved_clip_roots())


def test_a_file_outside_every_approved_root_is_refused(env, tmp_path):
    other = tmp_path / "elsewhere" / "deep" / "dir"
    other.mkdir(parents=True)
    f = other / "SIB_E42_clip14V.mp4"
    f.write_bytes(b"x" * (MIB + 1))
    with pytest.raises(ys.SpecError, match="not under an approved clip root"):
        ys.check_clip_file(f, ys.approved_clip_roots())


def test_a_symlinked_file_is_refused_even_when_its_target_is_inside_the_root(env):
    real = env.root / "Episode42" / "SIB_E42_clip14V.mp4"
    link = env.root / "Episode42" / "link.mp4"
    link.symlink_to(real)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.check_clip_file(link, ys.approved_clip_roots())


def test_a_symlinked_folder_on_the_way_is_refused_so_the_root_cannot_be_escaped(env, tmp_path):
    outside = tmp_path / "outside" / "deep" / "dir"
    outside.mkdir(parents=True)
    (outside / "SIB_E42_clip14V.mp4").write_bytes(b"x" * (MIB + 1))
    (env.root / "Episode43").symlink_to(outside)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.check_clip_file(env.root / "Episode43" / "SIB_E42_clip14V.mp4", ys.approved_clip_roots())


def test_a_dotdot_path_is_refused(env):
    sneaky = env.root / "Episode42" / ".." / "Episode42" / "SIB_E42_clip14V.mp4"
    with pytest.raises(ys.SpecError, match=r"'\.\.'"):
        ys.check_clip_file(sneaky, ys.approved_clip_roots())


def test_a_relative_path_is_refused(env):
    with pytest.raises(ys.SpecError, match="absolute"):
        ys.check_clip_file(Path("SIB_E42_clip14V.mp4"), ys.approved_clip_roots())


def test_a_directory_is_not_a_clip(env):
    folder = env.root / "Episode42" / "folder.mp4"
    folder.mkdir()
    with pytest.raises(ys.SpecError, match="not a regular file"):
        ys.check_clip_file(folder, ys.approved_clip_roots())


def test_a_file_too_small_or_too_large_is_refused(env, monkeypatch):
    f = env.root / "Episode42" / "SIB_E42_clip14V.mp4"
    monkeypatch.setattr(ys, "CLIP_MIN_BYTES", f.stat().st_size + 1)
    with pytest.raises(ys.SpecError, match="smaller than"):
        ys.check_clip_file(f, ys.approved_clip_roots())
    monkeypatch.setattr(ys, "CLIP_MIN_BYTES", 1)
    monkeypatch.setattr(ys, "CLIP_MAX_BYTES", f.stat().st_size - 1)
    with pytest.raises(ys.SpecError, match="larger than"):
        ys.check_clip_file(f, ys.approved_clip_roots())


def test_no_approved_root_means_every_clip_file_is_refused(env):
    with pytest.raises(ys.SpecError, match="no approved clip root"):
        ys.check_clip_file(env.root / "Episode42" / "SIB_E42_clip14V.mp4", [])


def test_a_configured_root_that_is_missing_a_symlink_or_too_shallow_is_refused(env, monkeypatch, tmp_path):
    monkeypatch.setenv("SIB_CLIP_ROOTS", str(tmp_path / "nope" / "a" / "b"))
    with pytest.raises(ys.SpecError, match="not an existing directory"):
        ys.approved_clip_roots()
    link = tmp_path / "linked"
    link.symlink_to(env.root)
    monkeypatch.setenv("SIB_CLIP_ROOTS", str(link))
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.approved_clip_roots()
    monkeypatch.setenv("SIB_CLIP_ROOTS", "/Users")
    with pytest.raises(ys.SpecError, match="not allowed|too shallow"):
        ys.approved_clip_roots()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SIB_CLIP_ROOTS", str(home))
    with pytest.raises(ys.SpecError, match="home directory"):
        ys.approved_clip_roots()


def test_without_the_variable_there_is_no_root_and_the_repo_names_no_personal_path(monkeypatch):
    monkeypatch.delenv("SIB_CLIP_ROOTS", raising=False)
    assert ys.approved_clip_roots() == []
    src = Path(ys.__file__).read_text() + Path(clips.__file__).read_text()
    assert "/Volumes/Public" not in src and "Documents/Business" not in src


def test_a_clip_outside_episodes_validates_only_with_clip_roots(env, tmp_path):
    f = env.root / "Episode42" / "SIB_E42_clip14V.mp4"
    thumb = env.card_v
    spec = dict(episode=42, video=f, thumbnail=thumb, title="t", description="d", visibility="private",
                publish_at=None, channel=CHANNEL)
    with pytest.raises(ys.SpecError, match="episodes/"):
        ys.validate(ys.UploadSpec(**spec))
    checked = ys.validate(ys.UploadSpec(**spec, clip_roots=tuple(ys.approved_clip_roots())))
    assert checked.path == f.resolve()


# ---------------------------------------------------------------------------
# Plan for one clip: title, description, file and card come from the manifest and the repo
# ---------------------------------------------------------------------------

def test_the_title_and_description_are_the_manifests_youtube_copy(env):
    p = clips.build_plan(env.manifest, 14, "V")
    assert p.title == "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
    assert p.description == env.manifest["clips"][0]["copy"]["youtube"]["text"]
    assert "View the full episode here:" in p.description and "https://youtu.be/OTHbF9IeQnw" in p.description


@pytest.mark.parametrize("orientation,name", [("V", "short-tiktok-1080x1920-blue.png"),
                                              ("H", "thumbnail-youtube-1920x1080-blue.png")])
def test_the_card_is_vertical_for_v_and_horizontal_for_h(orientation, name):
    rel = clips.thumbnail_relpath(42, 14, orientation)
    assert rel == f"hugosite/static/img/episode/Episode42/Clip14/d2/{name}"


def test_a_thumbnail_that_is_not_this_clips_card_for_this_orientation_is_refused(env):
    with pytest.raises(ys.SpecError, match="vertical card"):
        clips.check_thumbnail(env.card_h, env.repo, 42, 14, "V")  # the horizontal card for a Short
    other = env.card_v.parent.parent.parent / "Clip15" / "d2"
    other.mkdir(parents=True)
    (other / env.card_v.name).write_bytes(b"v")
    with pytest.raises(ys.SpecError, match="Clip14"):
        clips.check_thumbnail(other / env.card_v.name, env.repo, 42, 14, "V")
    assert clips.check_thumbnail(env.card_v, env.repo, 42, 14, "V") == env.card_v.resolve()


def test_the_video_is_found_by_the_manifests_file_name_and_verified_against_its_hash(env):
    plan = clips.build_plan(env.manifest, 14, "H")
    path = clips.clip_video_path(plan, ys.approved_clip_roots())
    assert path == (env.root / "Episode42" / "SIB_E42_clip14H.mp4").resolve()
    path.write_bytes(path.read_bytes()[:-1] + b"!")  # same size, other bytes
    with pytest.raises(ys.SpecError, match="sha256"):
        clips.clip_video_path(plan, ys.approved_clip_roots())
    path.write_bytes(b"x" * (MIB + 1))
    with pytest.raises(ys.SpecError, match="bytes"):
        clips.clip_video_path(plan, ys.approved_clip_roots())


def test_a_missing_clip_or_episode_is_named():
    with pytest.raises(clips.ClipError, match="clip 99"):
        clips.build_plan(make_manifest(42, (14,)), 99, "V")
    with pytest.raises(clips.ClipError, match="orientation"):
        clips.build_plan(make_manifest(42, (14,)), 14, "X")
    with pytest.raises(clips.ClipError, match="Episode 7"):
        clips.find_manifest([make_manifest(42, (14,))], 7)


# ---------------------------------------------------------------------------
# Ledger: 0600, atomic, one entry per (episode, clip, orientation)
# ---------------------------------------------------------------------------

def test_the_ledger_is_a_0600_file_in_a_0700_folder(env):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {"title": "t"})
    path = env.cfg / "clips-ledger.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(env.cfg).st_mode) == 0o700
    assert json.loads(path.read_text())["entries"]["E42/C14/V"]["status"] == "pending"


def test_a_second_reserve_of_the_same_key_is_refused_whatever_its_status(env):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {})
    for status in ("pending", "unknown", "scheduled"):
        led.update("E42/C14/V", status=status)
        with pytest.raises(clips.LedgerConflict, match=status):
            led.reserve("E42/C14/V", {})


def test_replace_keeps_the_old_entry_as_history(env):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {"video_id": "OLDOLDOLD11"})
    led.update("E42/C14/V", status="scheduled")
    led.reserve("E42/C14/V", {}, replace=True)
    e = led.get("E42/C14/V")
    assert e["status"] == "pending" and e["previous"][0]["video_id"] == "OLDOLDOLD11"


def test_release_removes_a_pending_entry_and_restores_the_replaced_one(env):
    led = clips.Ledger()
    led.reserve("a", {})
    led.release("a")
    assert led.get("a") is None
    led.reserve("b", {"video_id": "OLDOLDOLD11"})
    led.update("b", status="scheduled")
    led.reserve("b", {}, replace=True)
    led.release("b")
    assert led.get("b")["video_id"] == "OLDOLDOLD11" and led.get("b")["status"] == "scheduled"


def test_a_corrupt_ledger_is_a_loud_refusal_not_an_empty_one(env):
    env.cfg.mkdir(parents=True, exist_ok=True)
    os.chmod(env.cfg, 0o700)
    (env.cfg / "clips-ledger.json").write_text("{not json")
    os.chmod(env.cfg / "clips-ledger.json", 0o600)
    with pytest.raises(clips.LedgerError, match="not valid JSON"):
        clips.Ledger().entries()


def test_a_ledger_that_is_a_symlink_or_not_0600_is_refused(env, tmp_path):
    env.cfg.mkdir(parents=True, exist_ok=True)
    os.chmod(env.cfg, 0o700)
    target = tmp_path / "t.json"
    target.write_text("{}")
    (env.cfg / "clips-ledger.json").symlink_to(target)
    with pytest.raises(clips.LedgerError):
        clips.Ledger().entries()
    (env.cfg / "clips-ledger.json").unlink()
    (env.cfg / "clips-ledger.json").write_text('{"version": 1, "entries": {}}')
    os.chmod(env.cfg / "clips-ledger.json", 0o644)
    with pytest.raises(clips.LedgerError):
        clips.Ledger().entries()


# ---------------------------------------------------------------------------
# Known videos: ids that already exist on the channel
# ---------------------------------------------------------------------------

def test_known_videos_map_a_key_to_an_id(env):
    path = write_known(env.cfg, {"E42/C1/V": "9YGClNigYE8"})
    assert clips.load_known(path) == {"E42/C1/V": "9YGClNigYE8"}


def test_a_missing_known_videos_file_is_loud_unless_explicitly_allowed(env):
    missing = env.cfg / "nope.json"
    with pytest.raises(clips.KnownError, match="--allow-no-known"):
        clips.load_known(missing)
    assert clips.load_known(missing, allow_missing=True) == {}


@pytest.mark.parametrize("body", ['[1]', '{"E42/C1/V": "short"}', '{"nonsense": "9YGClNigYE8"}', 'nope'])
def test_a_malformed_known_videos_file_is_refused(env, body):
    path = env.cfg / "known-videos.json"
    path.write_text(body)
    os.chmod(path, 0o600)
    with pytest.raises(clips.KnownError):
        clips.load_known(path)


def test_known_videos_is_read_with_the_private_file_checks(env, tmp_path):
    path = write_known(env.cfg, {}, mode=0o644)
    with pytest.raises(clips.KnownError, match="safely"):
        clips.load_known(path)
    path.unlink()
    target = tmp_path / "t.json"
    target.write_text("{}")
    os.chmod(target, 0o600)
    path.symlink_to(target)
    with pytest.raises(clips.KnownError, match="safely"):
        clips.load_known(path)


# ---------------------------------------------------------------------------
# plan: no browser, one episode per day, distinct times, nothing skipped silently
# ---------------------------------------------------------------------------

def _plan(manifests, **kw):
    base = dict(known={}, ledger={}, start=date(2026, 12, 28), first_time=time(9, 0), spacing_min=30,
                episodes=None, today=date(2026, 12, 22), now=datetime(2026, 12, 22, 12, 0, tzinfo=ET))
    base.update(kw)
    return clips.plan_rows(manifests, **base)


def test_all_clips_of_one_episode_share_a_day_and_the_next_episode_gets_the_next_day():
    rows = _plan([make_manifest(42, (13, 14)), make_manifest(43, (1,))])
    by_ep = {}
    for r in rows:
        assert r.action == "schedule"
        by_ep.setdefault(r.episode, set()).add(r.when.date())
    assert by_ep == {42: {date(2026, 12, 28)}, 43: {date(2026, 12, 29)}}


def test_times_within_an_episode_are_distinct_start_at_nine_eastern_and_follow_clip_then_v_before_h():
    rows = _plan([make_manifest(42, (13, 14))])
    assert [(r.clip, r.orientation) for r in rows] == [(13, "V"), (13, "H"), (14, "V"), (14, "H")]
    assert [r.when.strftime("%H:%M") for r in rows] == ["09:00", "09:30", "10:00", "10:30"]
    assert len({r.when for r in rows}) == 4
    assert all(r.when.tzinfo is not None and r.when.utcoffset() == timedelta(hours=-5) for r in rows)


def test_spacing_and_first_time_are_configurable():
    rows = _plan([make_manifest(42, (1, 2))], first_time=time(7, 15), spacing_min=10)
    assert [r.when.strftime("%H:%M") for r in rows] == ["07:15", "07:25", "07:35", "07:45"]


def test_an_episode_that_does_not_fit_in_one_day_is_refused_not_wrapped_to_the_next():
    with pytest.raises(clips.PlanError, match="does not fit"):
        _plan([make_manifest(42, tuple(range(1, 30)))], spacing_min=30)


def test_clips_already_on_youtube_are_listed_with_their_reason_and_get_no_date():
    rows = _plan([make_manifest(42, (13, 14))],
                 known={"E42/C13/V": "9YGClNigYE8"},
                 ledger={"E42/C13/H": {"status": "scheduled", "video_id": "BBBBBBBBBBB"}})
    got = {(r.clip, r.orientation): r for r in rows}
    assert got[(13, "V")].action == "skip" and "known" in got[(13, "V")].reason
    assert got[(13, "H")].action == "skip" and "ledger" in got[(13, "H")].reason
    assert got[(14, "V")].action == got[(14, "H")].action == "schedule"
    assert got[(14, "V")].when.strftime("%H:%M") == "09:00"  # the skipped ones leave no gap in the day
    assert len(rows) == 4  # every (clip, orientation) is accounted for


def test_pending_and_unknown_ledger_entries_block_for_a_human_and_are_not_planned():
    rows = _plan([make_manifest(42, (14,))],
                 ledger={"E42/C14/V": {"status": "unknown"}, "E42/C14/H": {"status": "pending"}})
    assert {r.action for r in rows} == {"blocked"}
    assert all("reconcile" in r.reason for r in rows)


def test_an_episode_with_nothing_missing_takes_no_day():
    rows = _plan([make_manifest(42, (14,)), make_manifest(43, (1,))],
                 known={"E42/C14/V": "AAAAAAAAAAA", "E42/C14/H": "BBBBBBBBBBB"})
    assert {r.when.date() for r in rows if r.action == "schedule"} == {date(2026, 12, 28)}
    assert {r.episode for r in rows if r.action == "schedule"} == {43}


def test_the_episode_filter_lists_only_those_episodes():
    rows = _plan([make_manifest(42, (14,)), make_manifest(43, (1,))], episodes={43})
    assert {r.episode for r in rows} == {43}


def test_a_start_date_before_today_is_refused():
    with pytest.raises(clips.PlanError, match="before today"):
        _plan([make_manifest(42, (14,))], start=date(2026, 12, 21))


def test_the_table_names_the_key_the_time_and_a_summary_of_every_kind_of_row():
    rows = _plan([make_manifest(42, (13, 14))], known={"E42/C13/V": "9YGClNigYE8"},
                 ledger={"E42/C14/H": {"status": "unknown"}})
    text = clips.format_table(rows)
    assert "E42/C14/V" in text and "2026-12-28 09:00" in text
    assert "schedule: 2" in text and "skip: 1" in text and "blocked: 1" in text


def test_the_plan_command_never_opens_a_browser_or_writes_the_ledger(env, capsys):
    env.cfg.mkdir(parents=True, exist_ok=True)
    rc = ys.main(["plan", "--start", (date.today() + timedelta(days=2)).isoformat()])
    out = capsys.readouterr().out
    assert rc == 0 and "E42/C14/V" in out and "E42/C14/H" in out
    assert env.calls["login"] == 0 and env.calls["upload"] == []
    assert not (env.cfg / "clips-ledger.json").exists()


def test_the_plan_command_reads_known_videos_and_the_ledger(env, capsys):
    write_known(env.cfg, {"E42/C14/V": "9YGClNigYE8"})
    rc = ys.main(["plan", "--start", (date.today() + timedelta(days=2)).isoformat()])
    out = capsys.readouterr().out
    assert rc == 0 and "known" in out and "E42/C14/H" in out


def test_the_plan_command_refuses_a_bad_start_with_exit_2(env, capsys):
    assert ys.main(["plan", "--start", "2020-01-01"]) == 2
    assert "before today" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# upload-clip
# ---------------------------------------------------------------------------

def test_a_dry_run_prints_the_plan_and_touches_nothing(env, capsys):
    assert run(env, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "E42/C14/V" in out and "Episode 42 | Clip 14 | Tanya Bragin" in out
    assert "SIB_E42_clip14V.mp4" in out and "short-tiktok-1080x1920-blue.png" in out
    assert env.future.strftime("%Y-%m-%d %H:%M") in out and "America/New_York" in out
    assert env.calls["login"] == 0 and env.calls["upload"] == [] and env.calls["gate"] == []
    assert not (env.cfg / "clips-ledger.json").exists()


def test_the_login_is_checked_first_and_signed_out_uploads_nothing(env, capsys):
    env.login_code = ys.EXIT_NOT_SIGNED_IN
    assert run(env) == 75
    err = capsys.readouterr().err
    assert "login" in err and ys.LOGIN_COMMAND in err
    assert env.calls["upload"] == [] and not (env.cfg / "clips-ledger.json").exists()


def test_a_channel_choice_exit_is_passed_through(env):
    env.login_code = ys.EXIT_CHANNEL_CHOICE
    assert run(env) == 76 and env.calls["upload"] == []


def test_any_other_login_failure_uploads_nothing(env):
    env.login_code = 1
    assert run(env) == 1 and env.calls["upload"] == []


def test_a_scheduled_upload_passes_the_exact_plan_to_the_driver(env):
    assert run(env) == 0
    (spec,) = env.calls["upload"]
    assert spec.title == "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
    assert spec.description == env.manifest["clips"][0]["copy"]["youtube"]["text"]
    assert spec.visibility == "public" and spec.publish_at == env.future.replace(tzinfo=ET)
    assert spec.publish_at.utcoffset() == timedelta(hours=-5)
    assert spec.video == (env.root / "Episode42" / "SIB_E42_clip14V.mp4").resolve()
    assert spec.thumbnail == env.card_v.resolve()
    assert spec.channel == CHANNEL and spec.episode == 42
    assert spec.category == "Science & Technology"
    assert spec.refuse_if_title_exists is True
    assert spec.clip_roots == tuple(ys.approved_clip_roots())


def test_a_clip_carries_no_language_and_says_so_loudly(env, capsys):
    """Why: the live 2026-12-23 runs died at the language step; existing SIB clips have no language set in Studio and
    the owner never asked for one, so a clip must not force one (and must not hide that it did not)."""
    assert run(env) == 0
    (spec,) = env.calls["upload"]
    assert spec.language is None
    assert "language not set for clips: left as Studio's default" in capsys.readouterr().err


def test_the_episode_upload_still_defaults_to_setting_its_language():
    """Why: only clips opt out; the full-episode upload keeps setting and verifying en-US."""
    assert ys.UploadSpec.__dataclass_fields__["language"].default == "en-US"
    assert ys.ResumeSpec.__dataclass_fields__["language"].default == "en-US"


def test_a_horizontal_clip_uses_the_h_file_and_the_horizontal_card(env):
    assert run(env, orientation="H") == 0
    (spec,) = env.calls["upload"]
    assert spec.video.name == "SIB_E42_clip14H.mp4" and spec.thumbnail == env.card_h.resolve()


def test_the_ledger_says_pending_before_the_upload_starts_and_scheduled_after(env):
    assert run(env) == 0
    assert env.calls["ledger_at_upload"]["E42/C14/V"]["status"] == "pending"
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "scheduled" and e["video_id"] == "AAAAAAAAAAA"
    assert e["scheduled_at"] == env.future.replace(tzinfo=ET).isoformat()
    assert e["title"].startswith("Episode 42 | Clip 14")


def test_the_mac_is_kept_awake_around_the_upload_only(env):
    run(env)
    assert env.calls["awake"] == ["enter", "exit"]
    run(env, "--dry-run")
    assert env.calls["awake"] == ["enter", "exit"]


# REWRITTEN (owner decision 2026-12-23): these replace test_a_person_must_approve_a_scheduled_upload_and_a_refusal_
# changes_nothing, which asserted that a terminal/person gate stops a scheduled upload. Scheduling is now
# non-interactive: it needs the explicit --yes flag, and no terminal.

def test_scheduling_without_yes_refuses_with_the_plan_and_changes_nothing(env, capsys):
    assert run(env, yes=False) == 2
    cap = capsys.readouterr()
    assert "--yes" in cap.err and "E42/C14/V" in cap.out and "Episode 42 | Clip 14" in cap.out
    assert env.calls["login"] == 0 and env.calls["upload"] == [] and not (env.cfg / "clips-ledger.json").exists()


def test_unattended_with_piped_stdio_and_yes_proceeds_without_any_terminal_check(env, monkeypatch):
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: False)
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    monkeypatch.setattr(outbound, "require_approval", lambda a: pytest.fail("no approval prompt/terminal gate"))
    assert run(env) == 0
    assert len(env.calls["upload"]) == 1
    assert clips.Ledger().get("E42/C14/V")["status"] == "scheduled"


def test_the_daily_cap_refuses_the_next_clip_and_n_is_configurable(env, monkeypatch, capsys):
    monkeypatch.setenv("SIB_YT_MAX_UPLOADS_PER_DAY", "1")
    assert run(env, orientation="V") == 0
    assert run(env, orientation="H") == 2  # the second distinct clip (key) of the day
    assert "SIB_YT_MAX_UPLOADS_PER_DAY" in capsys.readouterr().err
    assert len(env.calls["upload"]) == 1


def test_the_daily_cap_defaults_to_25(env):
    assert clips.max_uploads_per_day({}) == 25
    assert clips.max_uploads_per_day({"SIB_YT_MAX_UPLOADS_PER_DAY": "7"}) == 7
    for bad in ("0", "-1", "x", ""):
        with pytest.raises(ys.SpecError):
            clips.max_uploads_per_day({"SIB_YT_MAX_UPLOADS_PER_DAY": bad})


def test_the_daily_cap_counts_only_todays_actions_and_not_private_tests(env, monkeypatch):
    monkeypatch.setenv("SIB_YT_MAX_UPLOADS_PER_DAY", "1")
    assert run(env, "--visibility", "private", schedule=False) == 0  # a test does not count
    led = clips.Ledger()
    led.reserve("E41/C1/V", {"title": "old"})
    led.update("E41/C1/V", status="scheduled")
    with led._locked() as entries:  # scheduled yesterday (UTC)
        entries["E41/C1/V"]["created"] = (datetime.now(ZoneInfo("UTC")) - timedelta(days=1)).isoformat(timespec="seconds")
    assert run(env) == 0


def test_an_invalid_cap_refuses_before_anything_opens(env, monkeypatch):
    monkeypatch.setenv("SIB_YT_MAX_UPLOADS_PER_DAY", "lots")
    assert run(env) == 2
    assert env.calls["login"] == 0 and env.calls["upload"] == []


def test_yes_does_not_bypass_the_quote_gate_or_the_duplicate_ledger_guard(env):
    assert run(env) == 0
    assert run(env) == 2  # same key again: ledger entry exists
    assert len(env.calls["upload"]) == 1


def test_a_private_test_upload_needs_no_person_and_is_marked_as_a_test(env):
    assert run(env, "--visibility", "private", schedule=False) == 0
    assert env.calls["gate"] == []
    (spec,) = env.calls["upload"]
    assert spec.visibility == "private" and spec.publish_at is None
    assert spec.title.startswith("[TEST] Episode 42 | Clip 14")
    led = clips.Ledger()
    assert led.get("E42/C14/V#test")["status"] == "private" and led.get("E42/C14/V") is None


def test_a_private_test_does_not_block_the_real_upload_of_the_same_clip(env):
    assert run(env, "--visibility", "private", schedule=False) == 0
    assert run(env) == 0
    assert len(env.calls["upload"]) == 2


def test_private_with_a_schedule_and_scheduled_without_one_are_refused(env, capsys):
    assert run(env, "--visibility", "private") == 2
    assert run(env, schedule=False) == 2
    assert env.calls["upload"] == []


def test_a_schedule_in_the_past_or_less_than_half_an_hour_ahead_is_refused(env, capsys):
    soon = (datetime.now(ET) + timedelta(minutes=10)).replace(second=0, microsecond=0)
    argv = ["upload-clip", "--episode", "42", "--clip", "14", "--orientation", "V", "--thumbnail", str(env.card_v),
            "--schedule", soon.strftime("%Y-%m-%dT%H:%M")]
    assert ys.main(argv) == 2
    assert "30 minutes" in capsys.readouterr().err
    argv[-1] = "2020-01-01T09:00"
    assert ys.main(argv) == 2 and env.calls["upload"] == []


def test_the_schedule_is_read_as_eastern_whatever_the_machines_zone(env, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert run(env) == 0
    (spec,) = env.calls["upload"]
    assert spec.publish_at.tzinfo == ET and spec.publish_at.hour == 9


def test_an_existing_ledger_entry_refuses_the_upload_and_the_message_names_replace(env, capsys):
    clips.Ledger().reserve("E42/C14/V", {"video_id": "OLDOLDOLD11"})
    assert run(env) == 2
    assert "--replace" in capsys.readouterr().err and env.calls["upload"] == []


def test_replace_overrides_the_ledger_and_keeps_the_old_entry(env):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {"video_id": "OLDOLDOLD11"})
    led.update("E42/C14/V", status="scheduled")
    assert run(env, "--replace") == 0
    (spec,) = env.calls["upload"]
    assert spec.refuse_if_title_exists is True  # replace is the ledger only
    assert led.get("E42/C14/V")["previous"][0]["video_id"] == "OLDOLDOLD11"


def test_a_known_video_refuses_the_upload_even_with_replace(env, capsys):
    write_known(env.cfg, {"E42/C14/V": "9YGClNigYE8"})
    assert run(env) == 2 and run(env, "--replace") == 2
    assert "9YGClNigYE8" in capsys.readouterr().err and env.calls["upload"] == []


def test_a_title_already_on_the_channel_refuses_and_releases_the_reservation(env, capsys):
    def hook(spec):
        raise ys.TitleExists(spec.title, ["ZZZZZZZZZZZ"])
    env.upload_hook = hook
    assert run(env) == 2
    assert "ZZZZZZZZZZZ" in capsys.readouterr().err
    assert clips.Ledger().get("E42/C14/V") is None
    assert len(env.calls["upload"]) == 1


def test_signed_out_inside_the_upload_releases_the_reservation_and_exits_75(env):
    def hook(spec):
        raise ys.NotSignedIn("redirected to sign-in")
    env.upload_hook = hook
    assert run(env) == 75
    assert clips.Ledger().get("E42/C14/V") is None


def test_the_id_is_recorded_as_soon_as_it_is_read_and_a_failed_read_back_leaves_unknown(env, capsys):
    def hook(spec):
        spec.on_video_id("AAAAAAAAAAA")
        raise ys.StudioError("verify-in-studio", "video AAAAAAAAAAA is saved but does not match the plan")
    env.upload_hook = hook
    assert run(env) == 1
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "unknown" and e["video_id"] == "AAAAAAAAAAA"
    assert "does not match" in e["detail"]
    assert "reconcile" in capsys.readouterr().err.lower()
    assert len(env.calls["upload"]) == 1  # never retried


def test_an_unexpected_failure_leaves_unknown_for_a_human_and_is_not_retried(env):
    def hook(spec):
        raise RuntimeError("boom")
    env.upload_hook = hook
    assert run(env) == 1
    assert clips.Ledger().get("E42/C14/V")["status"] == "unknown"
    assert len(env.calls["upload"]) == 1


def test_ctrl_c_during_the_upload_leaves_unknown_because_the_transfer_may_be_running(env):
    def hook(spec):
        raise KeyboardInterrupt()
    env.upload_hook = hook
    with pytest.raises(KeyboardInterrupt):
        run(env)
    assert clips.Ledger().get("E42/C14/V")["status"] == "unknown"
    assert env.calls["awake"] == ["enter", "exit"]


def test_a_second_run_after_a_failure_is_refused_until_a_human_reconciles(env):
    def hook(spec):
        raise ys.StudioError("details-form", "the form did not appear")
    env.upload_hook = hook
    assert run(env) == 1
    env.upload_hook = None
    assert run(env) == 2
    assert len(env.calls["upload"]) == 1


def test_a_missing_channel_setting_is_refused_before_anything_else(env, monkeypatch, capsys):
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL")
    assert run(env) == 2
    assert "SIB_YOUTUBE_CHANNEL" in capsys.readouterr().err
    assert env.calls["login"] == 0


def test_a_bad_clip_orientation_or_thumbnail_is_refused_before_login(env, capsys):
    assert run(env, clip=99) == 2
    assert run(env, thumb=env.card_h) == 2  # the horizontal card for a Short
    assert env.calls["login"] == 0 and env.calls["upload"] == []


def test_a_clip_file_that_does_not_match_the_manifest_hash_is_refused_before_login(env):
    f = env.root / "Episode42" / "SIB_E42_clip14V.mp4"
    f.write_bytes(f.read_bytes()[:-1] + b"!")
    assert run(env) == 2 and env.calls["login"] == 0


def test_a_replaced_clip_file_between_the_check_and_the_upload_is_the_drivers_recheck_to_catch(env):
    # the spec carries the resolved path; ys.validate/recheck_video compare device, inode and size at upload time
    assert run(env) == 0
    (spec,) = env.calls["upload"]
    assert spec.video.is_absolute() and not spec.video.is_symlink()


def test_no_clip_copy_or_code_uses_the_forbidden_word():
    for path in (Path(clips.__file__),):
        assert ("elas" + "tic") not in path.read_text().lower()


# ---------------------------------------------------------------------------
# Review round 1
# ---------------------------------------------------------------------------

EARLY = date(2026, 1, 1)


def test_a_missing_known_videos_file_makes_plan_and_upload_refuse_unless_allowed(env, capsys):
    (env.cfg / "known-videos.json").unlink()
    start = (date.today() + timedelta(days=2)).isoformat()
    assert ys.main(["plan", "--start", start]) == 2
    assert "--allow-no-known" in capsys.readouterr().err
    assert ys.main(["plan", "--start", start, "--allow-no-known"]) == 0
    assert run(env) == 2 and env.calls["upload"] == []
    assert run(env, "--allow-no-known") == 0


@pytest.mark.parametrize("n", [0, -5])
def test_spacing_must_be_positive(n, env, capsys):
    with pytest.raises(clips.PlanError, match="spacing"):
        _plan([make_manifest(42, (14,))], spacing_min=n)
    assert ys.main(["plan", "--start", (date.today() + timedelta(days=2)).isoformat(),
                    "--spacing-minutes", str(n)]) == 2


def test_the_per_day_limit_is_what_fits_before_midnight():
    # 09:00 start, 15 minutes apart: 09:00 .. 23:45 is 60 steps after the first, so 60 slots
    fits = make_manifest(42, tuple(range(1, 31)))  # 30 clips x V,H = 60
    too_many = make_manifest(42, tuple(range(1, 32)))  # 62 videos
    assert len(_plan([fits], spacing_min=15)) == 60
    with pytest.raises(clips.PlanError, match="at most 60"):
        _plan([too_many], spacing_min=15)
    assert clips.max_per_day(time(9, 0), 15) == 60
    assert clips.max_per_day(time(0, 0), 1) == 1440


def test_a_nonexistent_eastern_time_is_refused_by_the_parser_and_the_plan():
    with pytest.raises(ys.SpecError, match="does not exist"):
        ys.parse_publish_at("2027-03-14T02:30")
    with pytest.raises(clips.PlanError, match="does not exist"):
        _plan([make_manifest(42, (1, 2))], start=date(2027, 3, 14), first_time=time(1, 45), spacing_min=15,
              today=EARLY, now=datetime(2026, 1, 1, tzinfo=ET))


def test_an_ambiguous_eastern_time_is_refused_by_the_parser_and_the_plan():
    with pytest.raises(ys.SpecError, match="ambiguous"):
        ys.parse_publish_at("2026-11-01T01:30")
    with pytest.raises(clips.PlanError, match="ambiguous"):
        _plan([make_manifest(42, (1,))], start=date(2026, 11, 1), first_time=time(1, 0), spacing_min=30,
              today=EARLY, now=datetime(2026, 1, 1, tzinfo=ET))


def test_an_explicit_offset_is_never_ambiguous():
    assert ys.parse_publish_at("2026-11-01T01:30-04:00").hour == 1
    assert ys.parse_publish_at("2026-12-28T09:00").hour == 9


def test_a_partly_scheduled_episode_keeps_its_day_and_never_reuses_a_time():
    ledger = {"E42/C13/V": {"status": "scheduled", "video_id": "AAAAAAAAAAA",
                            "scheduled_at": datetime(2026, 12, 30, 9, 0, tzinfo=ET).isoformat()},
              "E42/C13/V#test": {"status": "private", "scheduled_at": None}}
    rows = _plan([make_manifest(42, (13, 14)), make_manifest(43, (1,))], ledger=ledger)
    todo = {(r.episode, r.clip, r.orientation): r.when for r in rows if r.action == "schedule"}
    mine = [todo[(42, 13, "H")], todo[(42, 14, "V")], todo[(42, 14, "H")]]
    assert {w.date() for w in mine} == {date(2026, 12, 30)}
    assert "09:00" not in [w.strftime("%H:%M") for w in mine] and len(set(mine)) == 3
    assert todo[(43, 1, "V")].date() == date(2026, 12, 28)  # the other episode's day is not consumed


def test_a_new_episode_never_lands_on_a_day_another_episode_already_uses():
    ledger = {"E42/C13/V": {"status": "scheduled",
                            "scheduled_at": datetime(2026, 12, 28, 9, 0, tzinfo=ET).isoformat()}}
    rows = _plan([make_manifest(42, (13,)), make_manifest(43, (1,))], ledger=ledger)
    assert {r.when.date() for r in rows if r.episode == 43 and r.action == "schedule"} == {date(2026, 12, 29)}


def test_slots_in_the_past_or_under_half_an_hour_away_are_flagged_not_scheduled():
    now = datetime(2026, 12, 28, 9, 10, tzinfo=ET)
    rows = _plan([make_manifest(42, (1, 2))], start=date(2026, 12, 28), now=now)
    assert [r.action for r in rows] == ["past", "past", "schedule", "schedule"]  # 09:00 09:30 | 10:00 10:30
    assert all("30 minutes" in r.reason for r in rows if r.action == "past")
    assert "past: 2" in clips.format_table(rows)


def test_the_original_error_is_printed_before_the_ledger_is_touched(env, monkeypatch, capsys):
    def hook(spec):
        raise RuntimeError("original boom")
    env.upload_hook = hook
    real = clips.Ledger.update

    def failing(self, key, **fields):
        if fields.get("status") == "unknown":
            raise clips.LedgerError("disk full")
        return real(self, key, **fields)
    monkeypatch.setattr(clips.Ledger, "update", failing)
    assert run(env) == 1
    err = capsys.readouterr().err
    assert "original boom" in err and "disk full" in err and err.index("original boom") < err.index("disk full")


# ---------------------------------------------------------------------------
# --resume-video-id: finish an EXISTING private test video whose ledger entry is 'unknown' (no upload)
# ---------------------------------------------------------------------------

RESUME_ID = "UABMVybkfpo"


def _unknown_test_entry(env, video_id=None):
    """What a failed private test upload leaves: the entry E42/C14/V#test, 'unknown', with the planned title."""
    def hook(spec):
        if video_id:
            spec.on_video_id(video_id)
        raise ys.StudioError("read-video-id", "no link")
    env.upload_hook = hook
    assert run(env, "--visibility", "private", schedule=False) == 1
    env.upload_hook = None
    env.calls["upload"].clear()


def _resume(env, *extra, vid=RESUME_ID):
    return run(env, "--visibility", "private", "--resume-video-id", vid, *extra, schedule=False)


@pytest.fixture
def adopted(env, monkeypatch):
    seen = []

    def adopt_video(spec, video_id, *, launch=None, headed=False):
        seen.append({"spec": spec, "id": video_id, "ledger": clips.Ledger().get("E42/C14/V#test")})
        return ys.UploadResult(video_id=video_id)
    monkeypatch.setattr(ys, "adopt_video", adopt_video)
    return seen


def test_resume_finishes_the_existing_private_video_without_uploading_and_fills_the_ledger(env, adopted):
    _unknown_test_entry(env)
    assert _resume(env) == 0
    assert env.calls["upload"] == []  # nothing was uploaded
    (a,) = adopted
    assert a["id"] == RESUME_ID and a["spec"].visibility == "private"
    assert a["ledger"]["video_id"] == RESUME_ID  # recorded before the thumbnail and read-back run
    e = clips.Ledger().get("E42/C14/V#test")
    assert e["status"] == "private" and e["video_id"] == RESUME_ID


def test_resume_is_accepted_again_for_the_entry_a_failed_resume_left_unknown_with_the_same_id(env, adopted):
    """Why: the 9th live test failed in the thumbnail step of a resume; the entry is 'unknown' WITH the video id, and
    the next attempt on that same video must be allowed (a different id stays refused, see below)."""
    _unknown_test_entry(env, video_id=RESUME_ID)
    assert clips.Ledger().get("E42/C14/V#test")["video_id"] == RESUME_ID
    assert _resume(env) == 0
    (a,) = adopted
    assert a["id"] == RESUME_ID
    assert clips.Ledger().get("E42/C14/V#test")["status"] == "private"


@pytest.mark.parametrize("why", ["no entry", "entry already private", "title differs", "other video id", "bad id",
                                 "scheduled resume, no entry for the real key"])
def test_resume_is_refused_unless_the_ledger_entry_is_unknown_and_matches_exactly(env, adopted, capsys, why):
    if why != "no entry":
        _unknown_test_entry(env, video_id="OTHEROTHER11" [:11] if why == "other video id" else None)
    led = clips.Ledger()
    if why == "entry already private":
        led.update("E42/C14/V#test", status="private")
    if why == "title differs":
        led.update("E42/C14/V#test", title="[TEST] some other title")
    vid = "short" if why == "bad id" else RESUME_ID
    code = (run(env, "--resume-video-id", vid, schedule=True) if why.startswith("scheduled") else _resume(env, vid=vid))
    assert code == 2 and adopted == [] and env.calls["upload"] == []
    if why != "no entry":
        assert led.get("E42/C14/V#test")["status"] in ("unknown", "private")  # untouched


def test_a_failed_resume_leaves_the_entry_unknown_with_the_id_and_is_not_retried(env, monkeypatch, capsys):
    _unknown_test_entry(env)
    calls = []

    def adopt_video(spec, video_id, *, launch=None, headed=False):
        calls.append(video_id)
        raise ys.StudioError("thumbnail", "no Uploaded thumbnail")
    monkeypatch.setattr(ys, "adopt_video", adopt_video)
    assert _resume(env) == 1
    e = clips.Ledger().get("E42/C14/V#test")
    assert e["status"] == "unknown" and e["video_id"] == RESUME_ID and calls == [RESUME_ID]


# ---------------------------------------------------------------------------
# --resume-video-id with --schedule: schedule an EXISTING private draft (the first live run left E42/C14/V 'unknown' with
# a private draft and no id). Nothing is uploaded; every other guard of a scheduled upload still applies.
# ---------------------------------------------------------------------------

SCHED_ID = "E6ZFppoMKeM"


def _unknown_real_entry(env, video_id=None):
    """What the live run left: E42/C14/V 'unknown', the real title, no id (the Schedule step failed)."""
    def hook(spec):
        if video_id:
            spec.on_video_id(video_id)
        raise ys.StudioError("schedule", "Element not found while scrolling into view")
    env.upload_hook = hook
    assert run(env) == 1
    env.upload_hook = None
    env.calls["upload"].clear()


@pytest.fixture
def scheduled_existing(env, monkeypatch):
    seen = []

    def schedule_existing(spec, video_id, *, launch=None, headed=False):
        seen.append({"spec": spec, "id": video_id, "ledger": clips.Ledger().get("E42/C14/V")})
        return ys.UploadResult(video_id=video_id)
    monkeypatch.setattr(ys, "schedule_existing", schedule_existing)
    monkeypatch.setattr(ys, "adopt_video", lambda *a, **k: pytest.fail("the private-test path was used"))
    return seen


def test_resume_with_schedule_schedules_the_existing_draft_and_records_it_in_the_ledger(env, scheduled_existing):
    _unknown_real_entry(env)
    assert run(env, "--resume-video-id", SCHED_ID) == 0
    assert env.calls["upload"] == []  # nothing was uploaded
    (a,) = scheduled_existing
    assert a["id"] == SCHED_ID and a["spec"].visibility == "public" and a["spec"].publish_at == env.future
    assert a["spec"].title == "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
    assert a["ledger"]["video_id"] == SCHED_ID  # recorded before the browser opens
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "scheduled" and e["video_id"] == SCHED_ID and e["scheduled_at"] == env.future.isoformat()


def test_a_scheduled_resume_that_fails_closed_leaves_the_entry_unknown_with_the_id(env, monkeypatch, capsys):
    """Why: when the 'Video scheduled' dialog does not match (or never shows), a human must check Studio: the ledger
    stays 'unknown' WITH the video id and the run exits 1, never 0."""
    _unknown_real_entry(env)

    def boom(spec, video_id, *, launch=None, headed=False):
        raise ys.StudioError("finish", "the Visibility dialog is still open 120s after Schedule was pressed")
    monkeypatch.setattr(ys, "schedule_existing", boom)
    assert run(env, "--resume-video-id", SCHED_ID) == 1
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "unknown" and e["video_id"] == SCHED_ID
    assert "still open" in capsys.readouterr().err


def test_resume_with_schedule_still_needs_yes_and_does_nothing_without_it(env, scheduled_existing, capsys):
    """Why: a scheduled upload is permission-gated; resuming must not be a way around --yes."""
    _unknown_real_entry(env)
    assert run(env, "--resume-video-id", SCHED_ID, yes=False) == 2
    assert scheduled_existing == [] and clips.Ledger().get("E42/C14/V")["status"] == "unknown"
    assert "--yes" in capsys.readouterr().err


def test_resume_with_schedule_keeps_the_daily_cap(env, scheduled_existing, monkeypatch, capsys):
    _unknown_real_entry(env)
    monkeypatch.setenv("SIB_YT_MAX_UPLOADS_PER_DAY", "1")
    clips.Ledger().reserve("E42/C14/H", {"title": "other"})  # another clip already put in the ledger today
    assert run(env, "--resume-video-id", SCHED_ID) == 2
    assert scheduled_existing == [] and "SIB_YT_MAX_UPLOADS_PER_DAY" in capsys.readouterr().err


def test_resume_with_schedule_keeps_the_known_videos_guard(env, scheduled_existing, capsys):
    _unknown_real_entry(env)
    write_known(env.cfg, {"E42/C14/V": "XXXXXXXXXXX"})
    assert run(env, "--resume-video-id", SCHED_ID) == 2
    assert scheduled_existing == [] and "already on the channel" in capsys.readouterr().err


@pytest.mark.parametrize("why", ["no entry", "entry already scheduled", "title differs", "other video id", "bad id"])
def test_resume_with_schedule_is_refused_unless_the_ledger_entry_is_unknown_and_matches(env, scheduled_existing, why):
    if why != "no entry":
        _unknown_real_entry(env, video_id="OTHEROTHER1" if why == "other video id" else None)
    led = clips.Ledger()
    if why == "entry already scheduled":
        led.update("E42/C14/V", status="scheduled")
    if why == "title differs":
        led.update("E42/C14/V", title="some other title")
    assert run(env, "--resume-video-id", "short" if why == "bad id" else SCHED_ID) == 2
    assert scheduled_existing == [] and env.calls["upload"] == []


def test_a_failed_scheduled_resume_leaves_the_entry_unknown_with_the_id_and_is_not_retried(env, monkeypatch, capsys):
    _unknown_real_entry(env)
    calls = []

    def schedule_existing(spec, video_id, *, launch=None, headed=False):
        calls.append(video_id)
        raise ys.StudioError("verify-in-studio", "scheduled for another time")
    monkeypatch.setattr(ys, "schedule_existing", schedule_existing)
    assert run(env, "--resume-video-id", SCHED_ID) == 1
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "unknown" and e["video_id"] == SCHED_ID and calls == [SCHED_ID]
    assert "Nothing was retried" in capsys.readouterr().err


@pytest.mark.quote_gate
def test_upload_clip_refuses_a_clip_with_no_recorded_quote_and_uploads_nothing(env, capsys):
    """Why: the quote card is the clip's thumbnail; a clip with no approved quote must not reach YouTube."""
    assert run(env) == 2 and env.calls["upload"] == []
    assert "E42 clip 14" in capsys.readouterr().err


@pytest.mark.quote_gate
def test_upload_clip_override_is_explicit(env):
    assert run(env, "--allow-missing-quote") == 0 and len(env.calls["upload"]) == 1


# ---------------------------------------------------------------------------
# Asana is the system of record for what is scheduled; the ledger is only the crash-safe in-progress lock
# ---------------------------------------------------------------------------

WATCH_URL = "https://www.youtube.com/watch?v=AAAAAAAAAAA"


def seed_asana(fake, slug="yt-v", ep=42, clip=14, notes_extra="", completed=False):
    """A clip parent task in the SIB project with one YouTube subtask; returns the subtask's task dict."""
    parent = fake.new_gid()
    fake.tasks[parent] = {"gid": parent, "name": f"Post Episode {ep} clip {clip}", "completed": False,
                          "notes": f"[sib-key: ep{ep}/clip{clip}]", "due_at": None, "parent": None,
                          "memberships": [{"project": {"gid": at.PROJECT_GID}, "section": None}]}
    sub = fake.new_gid()
    fake.tasks[sub] = {"gid": sub, "name": f"Schedule YouTube for E{ep} clip {clip}", "completed": completed,
                       "notes": f"[sib-key: ep{ep}/clip{clip}/{slug}]\nbody{notes_extra}", "due_at": None,
                       "parent": parent, "memberships": []}
    return fake.tasks[sub]


def seed_verify(fake, ep=42, clip=14, completed=False):
    parent = next(t for t in fake.tasks.values() if t["notes"].startswith(f"[sib-key: ep{ep}/clip{clip}]"))
    gid = fake.new_gid()
    fake.tasks[gid] = {"gid": gid, "name": "Verify YouTube clip is public", "completed": completed,
                       "notes": f"[sib-key: ep{ep}/clip{clip}/yt-verify]", "due_at": None,
                       "parent": parent["gid"], "memberships": []}
    return fake.tasks[gid]


def puts(fake):
    return [w for w in fake.writes() if w[0] == "PUT"]


def test_a_scheduled_clip_records_its_watch_url_and_time_but_the_subtask_stays_open(env):
    """Why (owner, 2026-12-23): scheduled is not done. The task is completed only when the video is PUBLIC, by
    verify-public; until then Asana holds the URL and the scheduled time and the subtask stays open."""
    sub = seed_asana(env.asana, "yt-v")
    assert run(env) == 0
    assert f"URL: {WATCH_URL}" in sub["notes"] and sub["completed"] is False
    assert f"Scheduled: {env.future.replace(tzinfo=ET).isoformat()}" in sub["notes"].splitlines()
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is False


def test_a_horizontal_clip_records_a_watch_url_on_the_yt_h_subtask(env):
    sub = seed_asana(env.asana, "yt-h")
    assert run(env, orientation="H") == 0
    assert f"URL: {WATCH_URL}" in sub["notes"] and sub["completed"] is False


def test_recording_twice_writes_nothing_the_second_time_and_never_duplicates_the_url(env):
    """Why: a rerun (or a reconcile after a lost reply) must not add a second URL line or a second write."""
    sub = seed_asana(env.asana)
    assert run(env) == 0
    n = len(puts(env.asana))
    assert clips.record_clip_in_asana("E42/C14/V", "AAAAAAAAAAA") is True
    assert len(puts(env.asana)) == n and sub["notes"].count("URL:") == 1


def test_an_asana_outage_never_fails_or_undoes_the_upload_and_prints_the_exact_command(env, capsys):
    """Why: the video exists on YouTube; failing the run would make a human re-upload it."""
    env.asana_down = True
    assert run(env) == 0
    e = clips.Ledger().get("E42/C14/V")
    assert e["status"] == "scheduled" and e["video_id"] == "AAAAAAAAAAA" and e["asana_pending"] is True
    err = capsys.readouterr().err
    assert ("python3 -m scripts.podcast_lib.asana_tracking record-url --key ep42/clip14/yt-v "
            f"--url {WATCH_URL} --no-complete --note \"Scheduled: {env.future.replace(tzinfo=ET).isoformat()}\" --apply") in err
    assert "WARNING" in err and "Asana" in err


def test_an_asana_write_failure_after_a_good_read_is_also_only_a_warning_and_leaks_no_token(env, capsys):
    sub = seed_asana(env.asana)
    env.asana.fail("PUT", f"/tasks/{sub['gid']}", "500")
    assert run(env) == 0
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is True and not sub["completed"]
    out, err = capsys.readouterr()
    assert ASANA_SENTINEL not in out + err and "asana_tracking record-url --key ep42/clip14/yt-v" in err


def test_a_missing_asana_subtask_is_a_warning_with_the_command_not_a_failed_upload(env, capsys):
    assert run(env) == 0
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is True
    assert "record-url --key ep42/clip14/yt-v" in capsys.readouterr().err


def test_a_private_test_upload_never_touches_asana(env):
    env.asana_down = True  # any session attempt would be a loud warning; a test upload makes none
    assert run(env, "--visibility", "private", schedule=False) == 0
    assert "asana_pending" not in clips.Ledger().get("E42/C14/V#test")
    assert env.asana.requests == []


def test_resume_with_schedule_records_in_asana_too(env, scheduled_existing):
    _unknown_real_entry(env)
    sub = seed_asana(env.asana)
    assert run(env, "--resume-video-id", SCHED_ID) == 0
    assert f"URL: https://www.youtube.com/watch?v={SCHED_ID}" in sub["notes"]
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is False


# ---- reconcile ---------------------------------------------------------------------------------

def _pending_entry(env, key="E42/C14/V", video="AAAAAAAAAAA", **fields):
    clips.Ledger().reserve(key, {"title": "t", "orientation": key[-1], "scheduled_at": "x"})
    clips.Ledger().update(key, status="scheduled", video_id=video, **fields)


def test_reconcile_dry_run_writes_nothing_and_apply_records_and_clears_the_flag(env, capsys):
    sub = seed_asana(env.asana)
    _pending_entry(env, asana_pending=True)
    assert ys.main(["reconcile"]) == 0
    assert puts(env.asana) == [] and clips.Ledger().get("E42/C14/V")["asana_pending"] is True
    assert "would record" in capsys.readouterr().out
    assert ys.main(["reconcile", "--apply"]) == 0
    assert f"URL: {WATCH_URL}" in sub["notes"] and sub["completed"] is False
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is False


def test_reconcile_is_idempotent_a_second_run_makes_no_asana_request(env):
    seed_asana(env.asana)
    _pending_entry(env, asana_pending=True)
    assert ys.main(["reconcile", "--apply"]) == 0
    before = len(env.asana.requests)
    assert ys.main(["reconcile", "--apply"]) == 0
    assert len(env.asana.requests) == before


def test_reconcile_picks_up_scheduled_entries_that_predate_the_flag_but_never_tests_or_unknown(env):
    sub = seed_asana(env.asana)
    _pending_entry(env)                                           # scheduled, no flag: made before this feature
    clips.Ledger().reserve("E42/C14/H", {"title": "t", "orientation": "H"})   # pending: no video yet
    clips.Ledger().reserve("E42/C14/V#test", {"title": "[TEST] t", "orientation": "V"})
    clips.Ledger().update("E42/C14/V#test", status="scheduled", video_id="BBBBBBBBBBB")
    assert ys.main(["reconcile", "--apply"]) == 0
    assert sub["notes"].count("URL:") == 1 and "BBBBBBBBBBB" not in sub["notes"]
    assert "asana_pending" not in clips.Ledger().get("E42/C14/H")


def test_reconcile_reports_a_failed_entry_exits_1_and_keeps_the_flag(env, capsys):
    _pending_entry(env, asana_pending=True)          # no subtask in Asana
    assert ys.main(["reconcile", "--apply"]) == 1
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is True
    assert "record-url --key ep42/clip14/yt-v" in capsys.readouterr().err


def test_reconcile_with_asana_down_changes_nothing_and_exits_1(env):
    env.asana_down = True
    _pending_entry(env, asana_pending=True)
    assert ys.main(["reconcile", "--apply"]) == 1
    assert clips.Ledger().get("E42/C14/V")["asana_pending"] is True


# ---- the duplicate guard consults Asana ------------------------------------------------------

def test_a_url_already_recorded_in_asana_refuses_the_upload_even_with_replace(env, capsys):
    """Why: Asana is the record of what is scheduled; known-videos.json is only a local cache of it."""
    seed_asana(env.asana, notes_extra="\nURL: https://www.youtube.com/shorts/ZZZZZZZZZZZ", completed=True)
    assert run(env) == 2 and env.calls["upload"] == []
    assert run(env, "--replace") == 2 and env.calls["upload"] == []
    err = capsys.readouterr().err
    assert "ZZZZZZZZZZZ" in err
    # the way out of a stale or wrong URL is named in the refusal itself
    assert "delete the URL: line" in err and "un-complete" in err


def test_an_asana_subtask_without_a_url_does_not_block_the_upload(env):
    seed_asana(env.asana)
    assert run(env) == 0 and len(env.calls["upload"]) == 1


def test_with_asana_unreachable_the_guard_is_skipped_loudly_and_known_videos_still_applies(env, capsys):
    env.asana_down = True
    assert run(env) == 0
    assert "guard skipped" in capsys.readouterr().err


def test_a_private_test_ignores_the_asana_guard(env):
    seed_asana(env.asana, notes_extra="\nURL: https://www.youtube.com/shorts/ZZZZZZZZZZZ")
    assert run(env, "--visibility", "private", schedule=False) == 0


# ---- review round 1 -------------------------------------------------------------------------------------------

def test_dry_run_makes_zero_asana_requests(env):
    """Why: --dry-run opens nothing; a read of Asana is still a request, so it is not made."""
    seed_asana(env.asana, notes_extra="\nURL: https://www.youtube.com/watch?v=ZZZZZZZZZZZ")
    assert run(env, "--dry-run") == 0
    assert env.asana.requests == []


def test_dry_run_note_names_the_skipped_asana_guard(env, capsys):
    run(env, "--dry-run")
    assert "Asana guard skipped" in capsys.readouterr().err


@pytest.mark.parametrize("url", ["https://www.youtube.com/watch?v=E6ZFppoMKeM", "https://youtu.be/E6ZFppoMKeM",
                                 "https://www.youtube.com/shorts/E6ZFppoMKeM"])
def test_resume_of_the_very_video_asana_records_is_allowed_in_any_url_form(env, scheduled_existing, url):
    _unknown_real_entry(env)
    seed_asana(env.asana, notes_extra=f"\nURL: {url}")
    assert run(env, "--resume-video-id", SCHED_ID) == 0


def test_resume_of_a_different_video_than_asana_records_is_refused(env, scheduled_existing, capsys):
    _unknown_real_entry(env)
    seed_asana(env.asana, notes_extra="\nURL: https://www.youtube.com/watch?v=ZZZZZZZZZZZ")
    assert run(env, "--resume-video-id", SCHED_ID) == 2
    assert scheduled_existing == [] and "ZZZZZZZZZZZ" in capsys.readouterr().err


def test_the_asana_client_is_closed_even_when_the_read_fails(monkeypatch):
    closed = []

    class C:
        def close(self):
            closed.append(1)
    monkeypatch.setattr(clips, "AsanaClient", lambda *a, **k: C())
    monkeypatch.setattr(clips, "load_token", lambda: "t")
    monkeypatch.setattr(at, "load_remote", lambda c: (_ for _ in ()).throw(AsanaError("read failed")))
    with pytest.raises(AsanaError):
        clips._asana_session(False)
    assert closed == [1]


# ---- verify-public: the follower that completes the Asana tasks once the video is really public ---------------

NOW = datetime(2026, 12, 28, 15, 0, tzinfo=ET)          # 6 h after the 09:00 slot
PUBLISH = datetime(2026, 12, 28, 9, 0, tzinfo=ET)
PUBLIC = "public"                                      # sentinel: a clean 200 that embeds the id asked for
ID_V, ID_H = "AAAAAAAAAAA", "BBBBBBBBBBB"


def embed(video_id):
    return (200, json.dumps({"title": "t", "html": f'<iframe src="https://www.youtube.com/embed/{video_id}?feature=oembed">'}))


@pytest.fixture
def vp(env, monkeypatch):
    """A scheduled clip in Asana: yt-v and yt-h (URL + Scheduled line each, open) and an open yt-verify, a fake public
    check and a fake clock."""
    sub = seed_asana(env.asana, notes_extra=f"\nURL: {WATCH_URL}\nScheduled: {PUBLISH.isoformat()}")
    gid = env.asana.new_gid()
    h = env.asana.tasks[gid] = {
        "gid": gid, "name": "yt-h", "completed": False, "due_at": None, "parent": sub["parent"], "memberships": [],
        "notes": f"[sib-key: ep42/clip14/yt-h]\nURL: https://www.youtube.com/watch?v={ID_H}\nScheduled: {PUBLISH.isoformat()}"}
    ver = seed_verify(env.asana)
    state = {"now": NOW, "answer": PUBLIC, "by_id": {}, "calls": []}

    def fetch(video_id):
        state["calls"].append(video_id)
        a = state["by_id"].get(video_id, state["answer"])
        if isinstance(a, Exception):
            raise a
        return embed(video_id) if a == PUBLIC else a
    monkeypatch.setattr(clips, "_oembed_fetch", fetch)
    monkeypatch.setattr(clips, "_now", lambda: state["now"])

    class V:
        pass
    v = V()
    v.sub, v.h, v.ver, v.state, v.parent = sub, h, ver, state, env.asana.tasks[sub["parent"]]
    return v


def test_public_videos_complete_both_youtube_subtasks_then_yt_verify_but_never_the_parent(env, vp):
    assert ys.main(["verify-public", "--apply"]) == 0
    assert vp.sub["completed"] and vp.h["completed"] and vp.ver["completed"]
    assert vp.parent["completed"] is False                  # only asana_tracking verify closes a parent


def test_verify_public_dry_run_writes_nothing(env, vp, capsys):
    assert ys.main(["verify-public"]) == 0
    assert env.asana.writes() == [] and vp.sub["completed"] is False
    assert "would complete" in capsys.readouterr().out


def test_verify_public_twice_makes_no_second_write(env, vp):
    assert ys.main(["verify-public", "--apply"]) == 0
    n = len(env.asana.writes())
    assert ys.main(["verify-public", "--apply"]) == 0
    assert len(env.asana.writes()) == n


@pytest.mark.parametrize("answer", [(401, ""), (403, ""), (404, "")])
def test_a_not_public_video_completes_nothing_and_before_its_time_is_only_pending(env, vp, answer, capsys):
    vp.state["answer"] = answer
    vp.state["now"] = PUBLISH - timedelta(hours=1)
    assert ys.main(["verify-public", "--apply"]) == 0
    assert not vp.sub["completed"] and not vp.ver["completed"] and env.asana.writes() == []
    out = capsys.readouterr().out
    assert "pending" in out and "2026-12-28" in out


@pytest.mark.parametrize("answer", [
    (429, ""), (500, ""), (503, ""), (301, ""), (302, ""), (200, "not json"),
    (200, json.dumps({"title": "t", "html": "<iframe src='https://www.youtube.com/embed/OTHEROTHER1'>"})),
    # F4: a redirect or any non-200 that CARRIES a body embedding the id is still unknown, never public
    (301, embed(ID_V)[1]), (302, embed(ID_V)[1]), (206, embed(ID_V)[1]), (204, embed(ID_V)[1]),
    ConnectionError("network down"), TimeoutError("slow")])
def test_anything_unclear_is_unknown_and_never_completes(env, vp, answer):
    """Why: only a clean 200 for THIS video is public. A rate limit, a redirect, a bad body, a timeout or a lost
    network is 'unknown', and unknown must never close a task."""
    vp.state["answer"] = answer
    vp.state["by_id"][ID_V] = vp.state["by_id"][ID_H] = answer
    vp.state["now"] = PUBLISH + timedelta(hours=1)          # due, inside the grace: unknown is only a wait, and
    #                                                         a (wrong) 'public' would complete the tasks
    assert ys.main(["verify-public", "--apply"]) == 0
    assert not vp.sub["completed"] and not vp.h["completed"] and not vp.ver["completed"]


def test_overdue_and_not_public_alerts_once_in_asana_and_exits_1_each_run(env, vp, capsys):
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=3)           # past the 2 h grace
    assert ys.main(["verify-public", "--apply"]) == 1
    err = capsys.readouterr().err
    # a 401/403/404 is not proof the video is private: embedding may be off, or it may be age-restricted
    assert "ALERT" in err and "not publicly embeddable or visible" in err and "check in Studio" in err
    assert sum(1 for ln in vp.sub["notes"].splitlines() if ln.startswith("ALERT: ")) == 1
    n = len(env.asana.writes())
    assert ys.main(["verify-public", "--apply"]) == 1       # still wrong: still exit 1 and still loud ...
    assert "ALERT" in capsys.readouterr().err
    assert len(env.asana.writes()) == n                      # ... but the Asana note is written only once
    assert not vp.sub["completed"]


def test_within_the_grace_it_is_only_pending(env, vp, capsys):
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=1)
    assert ys.main(["verify-public", "--apply"]) == 0
    assert "ALERT" not in capsys.readouterr().err and env.asana.writes() == []


def test_the_grace_is_configurable(env, vp):
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=1)
    assert ys.main(["verify-public", "--apply", "--grace-hours", "0.5"]) == 1


def test_overdue_and_unknown_exits_1_without_an_asana_alert_note(env, vp, capsys):
    vp.state["answer"] = TimeoutError("slow")
    vp.state["now"] = PUBLISH + timedelta(hours=5)
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "UNKNOWN" in capsys.readouterr().err and env.asana.writes() == []


def test_alert_dry_run_writes_nothing(env, vp):
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=3)
    assert ys.main(["verify-public"]) == 1
    assert env.asana.writes() == []


def _unscheduled_clip(env, clip=15, due=None, scheduled=None):
    """A clip in Needs approval whose YouTube subtasks have no URL yet; returns (yt-v, yt-h)."""
    v = seed_asana(env.asana, "yt-v", clip=clip)
    gid = env.asana.new_gid()
    h = env.asana.tasks[gid] = {"gid": gid, "name": "yt-h", "completed": False, "due_at": None, "parent": v["parent"],
                                "memberships": [], "notes": f"[sib-key: ep42/clip{clip}/yt-h]"}
    seed_verify(env.asana, clip=clip)
    for t in (v, h):
        if due is not None:
            t["due_at"] = due.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if scheduled:
            t["notes"] += f"\nScheduled: {scheduled}"
    return v, h


def test_a_clip_with_no_url_yet_is_left_alone_when_it_is_not_due(env, vp, capsys):
    """Why: a clip that is simply not scheduled yet is the normal state; the daily job must stay green and quiet."""
    _unscheduled_clip(env, due=NOW + timedelta(days=5))
    _unscheduled_clip(env, clip=16)                                   # no due date at all
    assert ys.main(["verify-public"]) == 0
    cap = capsys.readouterr()
    assert "UNKNOWN" not in cap.err and cap.out.count("clip15: not scheduled yet") == 1
    assert cap.out.count("clip16: not scheduled yet") == 1            # one quiet line per clip, not per subtask


def test_a_clip_with_no_url_whose_due_date_and_grace_have_passed_is_a_loud_unknown(env, vp, capsys):
    _unscheduled_clip(env, due=NOW - timedelta(hours=3))
    assert ys.main(["verify-public"]) == 1
    assert "UNKNOWN" in capsys.readouterr().err


def test_a_clip_with_no_url_inside_the_grace_is_still_only_waiting(env, vp):
    _unscheduled_clip(env, due=NOW - timedelta(hours=1))
    assert ys.main(["verify-public"]) == 0


def test_a_scheduled_line_without_a_url_is_a_loud_unknown_even_before_it_is_due(env, vp, capsys):
    """Why: a Scheduled: line says the video was scheduled; no URL beside it means the record is wrong (Maggie: no_url)."""
    _unscheduled_clip(env, scheduled=(NOW + timedelta(days=5)).isoformat())
    assert ys.main(["verify-public"]) == 1
    assert "UNKNOWN" in capsys.readouterr().err


def test_a_half_scheduled_clip_is_silent_for_the_missing_half_until_it_is_overdue(env, vp, capsys):
    vp.h["notes"] = "[sib-key: ep42/clip14/yt-h]"                    # yt-v has a URL, yt-h does not
    vp.h["due_at"] = (NOW + timedelta(days=2)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert ys.main(["verify-public", "--apply"]) == 0
    assert "UNKNOWN" not in capsys.readouterr().err and vp.sub["completed"] and not vp.ver["completed"]
    vp.h["due_at"] = (NOW - timedelta(hours=4)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "ep42/clip14/yt-h" in capsys.readouterr().err


def test_the_clips_due_date_is_the_fallback_when_the_subtask_has_none(env, vp):
    v, h = _unscheduled_clip(env)
    parent = env.asana.tasks[v["parent"]]
    parent["due_at"] = (NOW - timedelta(hours=5)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert ys.main(["verify-public"]) == 1


def test_a_posted_clip_with_no_url_is_skipped_before_the_no_url_check(env, vp):
    v, h = _unscheduled_clip(env, due=NOW - timedelta(days=9))
    env.asana.tasks[v["parent"]]["completed"] = True
    assert ys.main(["verify-public"]) == 0


@pytest.mark.parametrize("line,parses", [
    ("Scheduled: 2026-12-28T09:00:00-05:00", True), ("Scheduled for: 2026-12-28T09:00:00-05:00", True),
    ("Scheduled at: 2026-12-28T09:00:00-05:00", True),
    ("x Scheduled: 2026-12-28T09:00:00-05:00", False), ("Scheduled: 2026-12-28T09:00:00-05:00 extra", False),
    ("Scheduled: 2026-12-28T09:00:00-05:00 URL: https://evil.example/x", False), ("scheduled: 2026-12-28", False),
    ("Scheduled by: 2026-12-28T09:00:00-05:00", False), (" Scheduled: 2026-12-28T09:00:00-05:00", False)])
def test_the_scheduled_line_is_line_anchored_and_takes_no_extra_tokens(line, parses):
    class T:
        notes, due = f"[sib-key: x]\n{line}", None
    when, source = clips.scheduled_time(T)
    assert (source == "line") is parses


def test_verify_public_keeps_the_pat_out_of_its_output(env, vp, capsys):
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=3)
    ys.main(["verify-public", "--apply"])
    out, err = capsys.readouterr()
    assert ASANA_SENTINEL not in out + err


def test_verify_public_with_asana_down_fails_loud_and_changes_nothing(env, vp, capsys):
    env.asana_down = True
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "Asana" in capsys.readouterr().err


# ---- F1: a completed YouTube subtask is never taken as proof the video is public ---------------------------------

def test_yt_verify_never_closes_on_the_strength_of_subtasks_completed_by_hand_or_the_old_convention(env, vp, capsys):
    """Why: clips completed under the old convention (or by hand) were never checked; yt-verify must still ask YouTube."""
    vp.sub["completed"] = vp.h["completed"] = True
    vp.state["answer"] = (404, "")
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.ver["completed"] is False and "ALERT" in capsys.readouterr().err
    assert ID_V in vp.state["calls"] and ID_H in vp.state["calls"]


def test_completed_subtasks_that_really_are_public_let_yt_verify_close_without_touching_them(env, vp):
    vp.sub["completed"] = vp.h["completed"] = True
    assert ys.main(["verify-public", "--apply"]) == 0
    assert vp.ver["completed"] is True
    assert [w for w in puts(env.asana) if w[1].endswith(f"/tasks/{vp.sub['gid']}")] == []


def test_a_subtask_completed_without_a_url_cannot_vouch_for_yt_verify(env, vp, capsys):
    vp.h["completed"] = True
    vp.h["notes"] = "[sib-key: ep42/clip14/yt-h]"
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.ver["completed"] is False and "ep42/clip14/yt-h" in capsys.readouterr().err


# ---- backfilled by hand: completed + URL + public needs no Scheduled: line --------------------------------------

def _backfilled(vp, completed=True):
    """Both YouTube subtasks hold a URL but no Scheduled: line (recorded by hand, videos public for days)."""
    for t in (vp.sub, vp.h):
        t["notes"] = "\n".join(l for l in t["notes"].splitlines() if not l.startswith("Scheduled:"))
        t["completed"] = completed


def test_completed_public_subtasks_without_scheduled_lines_let_yt_verify_close(env, vp, capsys):
    """Why: hand-backfilled clips would otherwise stay red forever; there is nothing left to complete on the subtask."""
    _backfilled(vp)
    assert ys.main(["verify-public", "--apply"]) == 0
    assert vp.ver["completed"] is True and "UNKNOWN" not in capsys.readouterr().err
    assert [w for w in puts(env.asana) if w[1].endswith(f"/tasks/{vp.sub['gid']}")] == []


def test_completed_subtask_that_is_not_public_still_alerts_without_a_scheduled_line(env, vp, capsys):
    """Why: a completed subtask is still checked; a 404 must block yt-verify even when no schedule time is known."""
    _backfilled(vp)
    vp.state["by_id"][ID_H] = (404, "")
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.ver["completed"] is False and "ALERT" in capsys.readouterr().err


def test_open_public_subtask_without_scheduled_line_stays_unknown_and_open(env, vp, capsys):
    """Why: A1, an open public video with no Scheduled: line may be early or unlisted; a guess must not close it."""
    _backfilled(vp, completed=False)
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.sub["completed"] is False and vp.h["completed"] is False and vp.ver["completed"] is False
    assert "UNKNOWN" in capsys.readouterr().err


def test_completed_without_url_and_open_sibling_without_scheduled_stay_unknown(env, vp, capsys):
    """Why: only a completed subtask WITH a URL that is public vouches; a mixed clip stays open."""
    _backfilled(vp)
    vp.h["notes"] = "[sib-key: ep42/clip14/yt-h]"
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.ver["completed"] is False and "UNKNOWN" in capsys.readouterr().err


# ---- F2: yt-verify needs BOTH yt-v and yt-h -----------------------------------------------------------------

def test_yt_verify_stays_open_and_asks_for_apply_when_the_sibling_subtask_is_missing(env, vp, capsys):
    del env.asana.tasks[vp.h["gid"]]
    assert ys.main(["verify-public", "--apply"]) == 1
    assert vp.sub["completed"] is True and vp.ver["completed"] is False   # the video itself is still closed
    assert "run asana_tracking apply" in capsys.readouterr().err


# ---- F3: the Scheduled: line ------------------------------------------------------------------------------

def test_the_last_scheduled_line_wins(env, vp):
    future = (NOW + timedelta(days=9)).isoformat()
    vp.sub["notes"] = vp.sub["notes"].replace(f"Scheduled: {PUBLISH.isoformat()}",
                                              f"Scheduled: {future}\nScheduled: {PUBLISH.isoformat()}")
    assert ys.main(["verify-public", "--apply"]) == 0 and vp.sub["completed"] is True
    vp.sub["completed"] = vp.ver["completed"] = vp.h["completed"] = False
    vp.sub["notes"] += f"\nScheduled: {future}"
    assert ys.main(["verify-public", "--apply"]) == 0 and vp.sub["completed"] is False   # now the last is future


def test_public_before_its_scheduled_time_is_not_completed(env, vp, capsys):
    """Why: oEmbed says public for an unlisted or early-published video; the schedule says it is not due yet."""
    vp.state["now"] = PUBLISH - timedelta(hours=2)
    assert ys.main(["verify-public", "--apply"]) == 0
    assert not vp.sub["completed"] and not vp.ver["completed"] and env.asana.writes() == []
    assert "still in the future" in capsys.readouterr().out


def test_recording_a_new_scheduled_time_replaces_the_old_line_instead_of_adding_one(env):
    sub = seed_asana(env.asana)
    clips.record_clip_in_asana("E42/C14/V", ID_V, "2026-12-28T09:00:00-05:00")
    clips.record_clip_in_asana("E42/C14/V", ID_V, "2026-12-29T09:00:00-05:00")
    lines = sub["notes"].splitlines()
    assert [ln for ln in lines if ln.startswith("Scheduled:")] == ["Scheduled: 2026-12-29T09:00:00-05:00"]
    assert sum(1 for ln in lines if ln.startswith("URL:")) == 1


# ---- F8: no Scheduled: line ---------------------------------------------------------------------------------

def test_without_a_scheduled_line_it_falls_back_to_the_task_due_date(env, vp, capsys):
    for t in (vp.sub, vp.h):
        t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("Scheduled:"))
        t["due_at"] = PUBLISH.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    vp.state["answer"] = (404, "")
    vp.state["now"] = PUBLISH + timedelta(hours=3)
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "ALERT" in capsys.readouterr().err


def test_without_any_time_a_not_public_video_is_a_loud_low_confidence_unknown_never_silent(env, vp, capsys):
    for t in (vp.sub, vp.h):
        t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("Scheduled:"))
    vp.state["answer"] = (404, "")
    assert ys.main(["verify-public", "--apply"]) == 1
    err = capsys.readouterr().err
    assert "UNKNOWN" in err and "no Scheduled" in err and not vp.sub["completed"]


# ---- F3d: the oEmbed response is capped ---------------------------------------------------------------------

class _Resp:
    def __init__(self, status, chunks):
        self.status_code, self._chunks = status, chunks

    def iter_bytes(self):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _client(resp, seen=None):
    class C:
        def __init__(self, **kw):
            if seen is not None:
                seen["init"] = kw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, method, url, params=None, **kw):
            if seen is not None:
                seen.update(method=method, url=url, params=params, kw=kw)
            return resp
    return C


def test_public_check_asks_only_youtube_oembed_with_no_credentials(monkeypatch):
    seen = {}
    monkeypatch.setattr(clips.httpx, "Client", _client(_Resp(200, [b"{}"]), seen))
    assert clips._oembed_fetch(ID_V) == (200, "{}")
    assert seen["method"] == "GET" and seen["url"] == "https://www.youtube.com/oembed"
    assert seen["params"]["url"] == WATCH_URL.replace("AAAAAAAAAAA", ID_V) and seen["params"]["format"] == "json"
    assert seen["init"].get("follow_redirects") is False and not seen["init"].get("cookies")
    assert seen["init"].get("timeout") == 15.0


def test_an_oversized_oembed_body_is_unknown_not_public(monkeypatch):
    big = [b"x" * 40_000, b"x" * 40_000]
    monkeypatch.setattr(clips.httpx, "Client", _client(_Resp(200, big)))
    with pytest.raises(Exception):
        clips._oembed_fetch(ID_V)
    assert clips.public_status(ID_V) == "unknown"


def test_a_slow_oembed_body_is_cut_off_at_15_seconds_total(monkeypatch):
    ticks = iter([0.0, 0.0, 16.0, 16.0, 16.0])
    monkeypatch.setattr(clips, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(clips.httpx, "Client", _client(_Resp(200, [b"a", b"b", b"c"])))
    with pytest.raises(Exception):
        clips._oembed_fetch(ID_V)


# ---- F6: nothing free-form reaches the notes unchecked -----------------------------------------------------------

def test_an_invalid_ledger_scheduled_time_is_never_written_but_the_url_still_is(env, capsys):
    sub = seed_asana(env.asana)
    _pending_entry(env, asana_pending=True, scheduled_at="2026-12-28T09:00\nURL: https://evil.example/x")
    assert ys.main(["reconcile", "--apply"]) == 0
    assert "evil" not in sub["notes"] and f"URL: {WATCH_URL}" in sub["notes"] and "Scheduled:" not in sub["notes"]
    assert "no valid scheduled time" in capsys.readouterr().err.lower()


# ---- round 3 review ------------------------------------------------------------------------------------------

def _strip_times(vp):
    for t in (vp.sub, vp.h):
        t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("Scheduled:"))
        t["due_at"] = None


def test_a_public_video_with_no_scheduled_line_and_no_due_date_completes_nothing(env, vp, capsys):
    """Why: without a time the tool cannot tell a video that went public on schedule from one that was public early
    (or unlisted); it must not close a task on that, it must say so loudly."""
    _strip_times(vp)
    assert ys.main(["verify-public", "--apply"]) == 1
    err = capsys.readouterr().err
    assert "UNKNOWN" in err and "no Scheduled: line or due date" in err
    assert not vp.sub["completed"] and not vp.h["completed"] and not vp.ver["completed"] and env.asana.writes() == []


def test_everything_hand_completed_is_still_checked_against_youtube(env, vp, capsys):
    """Why: a clip closed by hand (yt-v, yt-h and yt-verify all complete) gets no free pass; anything not public past the
    grace is an ALERT, and nothing is re-opened."""
    for t in (vp.sub, vp.h, vp.ver):
        t["completed"] = True
    vp.state["answer"] = (404, "")
    assert ys.main(["verify-public", "--apply"]) == 1
    assert ID_V in vp.state["calls"] and ID_H in vp.state["calls"]
    assert "ALERT" in capsys.readouterr().err
    assert vp.sub["completed"] and vp.h["completed"] and vp.ver["completed"]


def test_everything_hand_completed_and_really_public_is_quiet_and_writes_nothing(env, vp, capsys):
    for t in (vp.sub, vp.h, vp.ver):
        t["completed"] = True
    assert ys.main(["verify-public", "--apply"]) == 0
    assert vp.state["calls"] and env.asana.writes() == [] and "ALERT" not in capsys.readouterr().err


def test_a_hand_completed_clip_without_a_url_is_unknown(env, vp, capsys):
    for t in (vp.sub, vp.h, vp.ver):
        t["completed"] = True
    vp.h["notes"] = "[sib-key: ep42/clip14/yt-h]"
    assert ys.main(["verify-public", "--apply"]) == 1
    err = capsys.readouterr().err
    assert "UNKNOWN" in err and "completed but has no recorded URL" in err


def test_a_posted_parent_is_history_and_is_not_asked_again(env, vp):
    vp.parent["completed"] = True
    for t in (vp.sub, vp.h, vp.ver):
        t["completed"] = True
    assert ys.main(["verify-public", "--apply"]) == 0 and vp.state["calls"] == []


# ---- the title check knows the clip's other orientation shares its title ---------------------------

def _sibling_ids(env, *, orientation="H"):
    assert run(env, orientation=orientation) == 0
    return env.calls["upload"][-1].title_ok_video_ids


def test_the_registered_other_orientation_is_passed_as_allowed_for_the_title_check(env):
    write_known(env.cfg, {"E42/C14/V": "VVVVVVVVVVV"})
    assert _sibling_ids(env) == frozenset({"VVVVVVVVVVV"})


def test_a_scheduled_ledger_entry_of_the_other_orientation_counts_and_a_failed_one_does_not(env):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {"video_id": "VVVVVVVVVVV"})
    led.update("E42/C14/V", status="unknown")
    assert _sibling_ids(env) == frozenset()
    led.update("E42/C14/V", status="scheduled")
    led.release("E42/C14/H")
    assert _sibling_ids(env) == frozenset({"VVVVVVVVVVV"})


def test_the_other_orientation_works_the_same_from_the_v_side(env):
    write_known(env.cfg, {"E42/C14/H": "HHHHHHHHHHH"})
    assert _sibling_ids(env, orientation="V") == frozenset({"HHHHHHHHHHH"})


def test_an_id_also_registered_to_another_clip_or_to_this_orientation_is_not_allowed(env):
    write_known(env.cfg, {"E42/C14/V": "VVVVVVVVVVV", "E42/C13/V": "VVVVVVVVVVV"})
    assert _sibling_ids(env) == frozenset()
    clips.Ledger().release("E42/C14/H")
    clips.Ledger().reserve("E42/C14/H", {"video_id": "VVVVVVVVVVV"})
    write_known(env.cfg, {"E42/C14/V": "VVVVVVVVVVV"})
    assert run(env, "--replace", orientation="H") == 0
    assert env.calls["upload"][-1].title_ok_video_ids == frozenset()


def test_replace_does_not_widen_the_title_check(env):
    write_known(env.cfg, {})
    assert _sibling_ids(env) == frozenset()
    clips.Ledger().update("E42/C14/H", status="scheduled", video_id="AAAAAAAAAAA")
    assert run(env, "--replace", orientation="H") == 0
    assert env.calls["upload"][-1].title_ok_video_ids == frozenset() and env.calls["upload"][-1].refuse_if_title_exists


def test_an_unreadable_ledger_refuses_before_any_upload(env, capsys):
    clips.Ledger().path.parent.mkdir(parents=True, exist_ok=True)
    clips.Ledger().path.write_text("{not json")
    os.chmod(clips.Ledger().path, 0o600)
    assert run(env, orientation="H") == 2
    assert env.calls["upload"] == []


# ---- round 4 review ------------------------------------------------------------------------------------------

def _due_only(vp, due):
    for t in (vp.sub, vp.h):
        t["notes"] = "\n".join(ln for ln in t["notes"].splitlines() if not ln.startswith("Scheduled:"))
        t["due_at"] = due.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_a_due_date_may_judge_overdue_but_never_lets_a_public_video_complete(env, vp, capsys):
    """Why: the due date is a planning date, not the time the video was scheduled for; public + due date only is
    low-confidence, exactly like no time at all."""
    _due_only(vp, PUBLISH)                                   # long past at NOW
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "UNKNOWN" in capsys.readouterr().err
    assert not vp.sub["completed"] and not vp.h["completed"] and not vp.ver["completed"] and env.asana.writes() == []


def test_a_due_date_still_decides_alert_for_a_video_that_is_not_public(env, vp, capsys):
    _due_only(vp, PUBLISH)
    vp.state["answer"] = (404, "")
    assert ys.main(["verify-public", "--apply"]) == 1
    assert "ALERT" in capsys.readouterr().err


def test_a_date_only_scheduled_line_is_read_as_the_end_of_that_day_in_new_york(env, vp):
    for t in (vp.sub, vp.h):
        t["notes"] = t["notes"].replace(f"Scheduled: {PUBLISH.isoformat()}", "Scheduled: 2026-12-28")
    vp.state["now"] = datetime(2026, 12, 28, 23, 0, tzinfo=ET)          # before 23:59:59 ET: not due yet
    assert ys.main(["verify-public", "--apply"]) == 0
    assert not vp.sub["completed"] and env.asana.writes() == []
    vp.state["now"] = datetime(2026, 12, 29, 0, 30, tzinfo=ET)          # after the end of the day
    assert ys.main(["verify-public", "--apply"]) == 0 and vp.sub["completed"] and vp.h["completed"] and vp.ver["completed"]


def test_a_naive_scheduled_time_is_read_as_the_end_of_that_day_in_new_york_not_a_crash(env, vp):
    for t in (vp.sub, vp.h):
        t["notes"] = t["notes"].replace(f"Scheduled: {PUBLISH.isoformat()}", "Scheduled: 2026-12-28T09:00")
    vp.state["now"] = datetime(2026, 12, 28, 15, 0, tzinfo=ET)          # a naive 09:00 would be past; end of day is not
    assert ys.main(["verify-public", "--apply"]) == 0 and not vp.sub["completed"]


def test_the_scheduled_time_helper_is_always_timezone_aware(monkeypatch):
    class T:
        notes, due = "Scheduled: 2026-12-28", datetime(2026, 12, 28, 9, 0)      # naive due date too
    when, source = clips.scheduled_time(T)
    assert when.tzinfo is not None and (when.hour, when.minute) == (23, 59) and source == "line"
    T.notes = "no line"
    when, source = clips.scheduled_time(T)
    assert when.tzinfo is not None and source == "due" and (when.hour, when.minute) == (23, 59)


def test_writing_still_requires_iso_with_offset(env):
    assert clips.scheduled_line("2026-12-28") is None and clips.scheduled_line("2026-12-28T09:00") is None
    assert clips.scheduled_line("2026-12-28T09:00:00-05:00") == "Scheduled: 2026-12-28T09:00:00-05:00"


def test_an_unscheduled_clip_that_still_lacks_yt_h_is_quiet_until_it_is_in_flight(env, vp, capsys):
    """Why: 'run apply' for a missing sibling matters once the clip is scheduled; before that it is not an alarm."""
    v = seed_asana(env.asana, "yt-v", clip=17)
    assert ys.main(["verify-public"]) == 0
    assert "run asana_tracking apply" not in capsys.readouterr().err
