"""clip_manifest: the record of finished clips, and the Asana todos healed from it.

Asana is tests/asana_fakes.FakeAsana, Drive is tests/buffer_fakes.FakeGws, git runs against a local bare repo.
No network.
"""
from __future__ import annotations

import copy
import io
import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import clip_manifest as cm
from scripts.podcast_lib import drive_share
from scripts.podcast_lib.asana_client import AsanaClient
from scripts.podcast_lib.clip_files import VideoInfo
from tests.asana_fakes import FakeAsana
from tests.buffer_fakes import FakeGws

TOKEN = "PAT-SENTINEL-0123456789abcdef"
TODAY = date(2026, 12, 13)          # a Sunday
ACCOUNT = "gws-clips-test"


def copy_block(n: int) -> dict:
    link = "https://youtu.be/OTHbF9IeQnw"
    return {"youtube": {"title": f"Episode 46 | Clip {n} | Jenny White", "text": f"yt {n}\n{link}"},
            "linkedin_page": {"text": f"li {n}\n{link}"}, "x": {"text": f"x {n}"},
            "instagram": {"text": f"ig {n}"}, "facebook": {"text": f"fb {n}"}}


def spec_for(*numbers: int) -> dict:
    return {"guest": "Jenny White", "guest_title": "Strategic Account Director",
            "youtube_full": "https://youtu.be/OTHbF9IeQnw",
            "clips": [{"clip": n, "title": f"Title {n}", "description": f"Description {n}",
                       "copy": copy_block(n)} for n in numbers]}


@pytest.fixture
def media(tmp_path: Path) -> Path:
    d = tmp_path / "media" / "Episode46"
    d.mkdir(parents=True)
    for n in (1, 2):
        for v in ("V", "H"):
            (d / f"SIB_E46_clip{n}{v}.mp4").write_bytes(f"clip {n} {v}".encode())
    return d


def probe(path: Path) -> VideoInfo:
    return VideoInfo(1080, 1920, 41.5) if path.stem.endswith("V") else VideoInfo(1920, 1080, 41.5)


def build(media: Path, *numbers: int, **kw) -> dict:
    return cm.build_manifest(46, spec_for(*(numbers or (1, 2))), media, probe=probe, **kw)


# ---- manifest ---------------------------------------------------------------

def test_manifest_records_what_is_needed_to_verify_and_post_each_file(media: Path):
    m = build(media, 1)
    assert (m["schema"], m["version"], m["episode"]) == ("sib-clips-manifest", 1, 46)
    clip = m["clips"][0]
    v = clip["files"]["V"]
    assert v == {"name": "SIB_E46_clip1V.mp4", "bytes": len(b"clip 1 V"),
                 "sha256": "%s" % __import__("hashlib").sha256(b"clip 1 V").hexdigest(),
                 "duration_s": 41.5, "width": 1080, "height": 1920}
    assert clip["files"]["H"]["width"] == 1920
    assert set(clip["copy"]) == set(cm.PLATFORMS)
    assert "linkedin_profile" not in cm.PLATFORMS  # clips never go to the personal profile
    cm.validate(m)


def test_a_clip_missing_one_ratio_is_refused(media: Path):
    (media / "SIB_E46_clip1H.mp4").unlink()
    with pytest.raises(cm.ManifestError, match="clip1H|H file"):
        build(media, 1)


def test_a_missing_platform_copy_is_refused(media: Path):
    spec = spec_for(1)
    del spec["clips"][0]["copy"]["instagram"]
    with pytest.raises(cm.ManifestError, match="instagram"):
        cm.build_manifest(46, spec, media, probe=probe)


def test_copy_over_a_platform_limit_is_refused_before_anything_is_recorded(media: Path):
    spec = spec_for(1)
    spec["clips"][0]["copy"]["x"]["text"] = "a" * 281
    with pytest.raises(cm.ManifestError, match="280"):
        cm.build_manifest(46, spec, media, probe=probe)


# The repo is public: these must never reach the branch.
@pytest.mark.parametrize("leak", [
    "see https://drive.google.com/file/d/1uccCx2q1uPETCdTJ7rqxPy4pIN-9eS_Y/view",
    "drive.google.com/open?id=abc",
    "https://drive.usercontent.google.com/download?id=abc",
    "https://example-bucket.s3.amazonaws.com/clip.mp4?X-Amz-Signature=deadbeef",
    "folder 1uccCx2q1uPETCdTJ7rqxPy4pIN-9eS_Y",
    "mail me at someone@example.com",
    "key ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "pat 2/1234567890123/1234567890123:0123456789abcdef0123456789abcdef",
    "https://user:pw@softwareinblue.com/x",
])
def test_links_ids_tokens_and_emails_are_refused_anywhere_in_the_manifest(media: Path, leak: str):
    m = build(media, 1)
    for target in (("description",), ("copy", "facebook", "text"), ("title",)):
        bad = copy.deepcopy(m)
        node = bad["clips"][0]
        for key in target[:-1]:
            node = node[key]
        node[target[-1]] = leak
        with pytest.raises(cm.ManifestError):
            cm.validate(bad)


def test_public_show_links_and_product_names_are_allowed(media: Path):
    m = build(media, 1)
    m["clips"][0]["copy"]["facebook"]["text"] = ("Node.js at https://softwareinblue.com/46 and "
                                                 "https://www.youtube.com/watch?v=OTHbF9IeQnw")
    cm.validate(m)


def test_an_unknown_field_is_refused(media: Path):
    m = build(media, 1)
    m["clips"][0]["files"]["V"]["drive_id"] = "x"
    with pytest.raises(cm.ManifestError, match="drive_id"):
        cm.validate(m)


@pytest.mark.parametrize("line", ["URL: https://youtu.be/x", "[sib-key: ep1/clip1]", "<sib-manifest v1>"])
def test_copy_cannot_forge_asana_note_lines(media: Path, line: str):
    m = build(media, 1)
    m["clips"][0]["copy"]["linkedin_page"]["text"] = "hello\n" + line
    with pytest.raises(cm.ManifestError):
        cm.validate(m)


def test_a_later_publish_keeps_the_clips_already_recorded(media: Path):
    first = build(media, 1, start=date(2026, 12, 14))
    second = build(media, 2)
    merged = cm.merge(first, second)
    assert [c["clip"] for c in merged["clips"]] == [1, 2]
    again = cm.merge(merged, build(media, 1))  # re-publish without dates keeps the date
    assert again["clips"][0]["post_date"] == "2026-12-14"


# ---- Drive ------------------------------------------------------------------

@pytest.fixture
def gws(monkeypatch: pytest.MonkeyPatch) -> FakeGws:
    fake = FakeGws()
    monkeypatch.setattr(drive_share, "_gws", fake)
    monkeypatch.setenv(cm.GWS_CONFIG_ENV, ACCOUNT)
    return fake


def test_upload_is_idempotent_and_never_shares(media: Path, gws: FakeGws):
    m = build(media)
    cm.upload_finals(m, media)
    assert len(gws.uploads) == 4
    cm.upload_finals(m, media)
    assert len(gws.uploads) == 4
    assert gws.count("permissions") == 0


def test_upload_uses_only_the_configured_account(media: Path, gws: FakeGws, monkeypatch):
    seen: list[list[str]] = []

    def spy(args, **kw):
        seen.append(drive_share.gws_accounts())
        return gws(args, **kw)
    monkeypatch.setattr(drive_share, "_gws", spy)
    cm.upload_finals(build(media, 1), media)
    assert seen and all(names == [ACCOUNT] for names in seen)


@pytest.mark.parametrize("value", ["", "gws-gmail-ctindel", "a,b"])
def test_upload_refuses_without_one_non_personal_account(media: Path, gws: FakeGws, monkeypatch, value: str):
    monkeypatch.setenv(cm.GWS_CONFIG_ENV, value)
    with pytest.raises(cm.ManifestError, match=cm.GWS_CONFIG_ENV):
        cm.upload_finals(build(media, 1), media)
    assert gws.calls == []


def test_a_thumbnail_image_is_uploaded_too(media: Path, gws: FakeGws):
    (media / "SIB_E46_clip1_thumbnail.png").write_bytes(b"png")
    spec = spec_for(1)
    spec["clips"][0]["thumbnail"] = "SIB_E46_clip1_thumbnail.png"
    cm.upload_finals(cm.build_manifest(46, spec, media, probe=probe), media)
    assert {f["name"]: f["mimeType"] for f in gws.files.values()}["SIB_E46_clip1_thumbnail.png"] == "image/png"


def test_a_file_changed_after_the_manifest_is_not_uploaded(media: Path, gws: FakeGws):
    m = build(media, 1)
    (media / "SIB_E46_clip1V.mp4").write_bytes(b"re-rendered")
    with pytest.raises(cm.ManifestError, match="changed"):
        cm.upload_finals(m, media)


def test_gws_child_keeps_user_and_home(monkeypatch):
    real = _REAL_GWS
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(argv, 0, "{}", "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("USER", "someone")
    monkeypatch.setenv("HOME", "/h")
    real(["drive", "files", "list"], account=ACCOUNT)
    assert (seen["USER"], seen["HOME"]) == ("someone", "/h")


_REAL_GWS = drive_share._gws  # bound at import, before the autouse guard replaces it


# ---- git branch -------------------------------------------------------------

def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "config", "user.name", "t")
    (work / "site.txt").write_text("site")
    git(work, "add", "site.txt")
    git(work, "commit", "-qm", "init")
    git(work, "push", "-q", "origin", "HEAD:main")
    return work


@pytest.mark.real_process
def test_publishing_the_manifest_touches_only_its_own_branch(repo: Path, media: Path):
    main_before = git(repo, "rev-parse", "origin/main")
    head_before = git(repo, "rev-parse", "HEAD")
    assert cm.push_manifest(build(media, 1), repo) is True
    git(repo, "fetch", "-q", "origin")
    assert git(repo, "rev-parse", "origin/main") == main_before
    assert git(repo, "rev-parse", "HEAD") == head_before
    assert git(repo, "status", "--porcelain") == ""
    files = git(repo, "ls-tree", "-r", "--name-only", "origin/clip-manifests").splitlines()
    assert files == ["episodes/Episode46/SIB_E46_clips_manifest.json"]


@pytest.mark.real_process
def test_pushing_again_is_a_noop_and_adding_clips_keeps_earlier_ones(repo: Path, media: Path):
    cm.push_manifest(build(media, 1), repo)
    assert cm.push_manifest(build(media, 1), repo) is False
    assert cm.push_manifest(build(media, 2), repo) is True
    manifests = cm.read_manifests(repo)
    assert [c["clip"] for c in manifests[0]["clips"]] == [1, 2]


@pytest.mark.real_process
def test_no_branch_yet_means_no_manifests(repo: Path):
    assert cm.read_manifests(repo) == []


@pytest.mark.real_process
def test_an_unreachable_remote_is_an_error_not_an_empty_list(repo: Path, tmp_path: Path):
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    with pytest.raises(cm.ManifestError):
        cm.read_manifests(repo)


# ---- Asana self-healing -----------------------------------------------------

@pytest.fixture
def fake() -> FakeAsana:
    return FakeAsana()


def client_for(fake: FakeAsana, tmp_path: Path, apply: bool) -> AsanaClient:
    return AsanaClient(TOKEN, writes_enabled=apply, transport=fake.transport(),
                       log_path=tmp_path / "sib-asana" / "writes.jsonl", sleep=lambda s: None)


def reconcile(manifests, fake, tmp_path, *, apply=True, today=TODAY, **kw) -> str:
    out = io.StringIO()
    client = client_for(fake, tmp_path, apply)
    cm.reconcile(client, manifests, today=today, apply=apply, out=out, **kw)
    client.close()
    return out.getvalue()


def by_key(fake: FakeAsana) -> dict:
    return {at.marker_key(t["notes"]): t for t in fake.tasks.values()}


def test_reconcile_creates_what_the_producer_did_not(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media)], fake, tmp_path)
    tasks = by_key(fake)
    for n in (1, 2):
        for s in at.CLIP_SUBTASKS:
            assert f"ep46/clip{n}/{s.slug}" in tasks
    notes = tasks["ep46/clip1"]["notes"]
    for platform in cm.PLATFORMS:
        assert f"--- copy: {platform} ---" in notes
    assert "Title 1" in notes and "SIB_E46_clip1V.mp4" in notes and "Software_in_Blue/Episode46" in notes
    # Mon/Wed slots in clip order, after today
    assert tasks["ep46/clip1"]["due_at"].startswith("2026-12-14")
    assert tasks["ep46/clip2"]["due_at"].startswith("2026-12-16")


def test_reconcile_twice_writes_nothing_the_second_time(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media)], fake, tmp_path)
    count, snapshot = len(fake.tasks), json.dumps(fake.tasks, sort_keys=True, default=str)
    out = reconcile([build(media)], fake, tmp_path, today=date(2026, 12, 20))
    assert len(fake.tasks) == count
    assert json.dumps(fake.tasks, sort_keys=True, default=str) == snapshot
    assert "nothing missing" in out


def test_reconcile_never_edits_an_existing_task(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media, 1)], fake, tmp_path)
    parent = by_key(fake)["ep46/clip1"]
    parent["notes"] = "[sib-key: ep46/clip1]\nedited by the owner"
    reconcile([build(media)], fake, tmp_path)      # clip 2 is new, so this run does write
    assert "ep46/clip2" in by_key(fake)
    assert by_key(fake)["ep46/clip1"]["notes"] == "[sib-key: ep46/clip1]\nedited by the owner"


def test_reconcile_fills_a_half_created_clip_with_the_parents_date(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media, 1)], fake, tmp_path)
    lost = by_key(fake)["ep46/clip1/yt-h"]
    del fake.tasks[lost["gid"]]
    reconcile([build(media, 1)], fake, tmp_path, today=date(2027, 2, 1))
    tasks = by_key(fake)
    assert tasks["ep46/clip1/yt-h"]["due_at"] == tasks["ep46/clip1"]["due_at"]


def test_reconcile_uses_the_manifest_date_and_rolls_a_past_one_forward(media: Path, fake: FakeAsana,
                                                                       tmp_path: Path):
    m = build(media)
    m["clips"][0]["post_date"] = "2027-01-04"
    m["clips"][1]["post_date"] = "2026-12-07"   # healed late
    reconcile([m], fake, tmp_path)
    tasks = by_key(fake)
    assert tasks["ep46/clip1"]["due_at"].startswith("2027-01-04")
    assert tasks["ep46/clip2"]["due_at"].startswith("2027-01-06")


def test_reconcile_honours_a_skip_window(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media, 1)], fake, tmp_path, skip=(date(2026, 12, 14), date(2026, 12, 31)))
    assert by_key(fake)["ep46/clip1"]["due_at"].startswith("2027-01-04")


def test_dry_run_names_what_is_missing_and_writes_nothing(media: Path, fake: FakeAsana, tmp_path: Path):
    out = reconcile([build(media, 1)], fake, tmp_path, apply=False)
    assert "ep46/clip1" in out and "DRY RUN" in out
    assert fake.tasks == {}


def test_reconcile_refuses_to_duplicate_a_hand_made_task(media: Path, fake: FakeAsana, tmp_path: Path):
    reconcile([build(media, 1)], fake, tmp_path)
    for t in list(fake.tasks.values()):
        if at.marker_key(t["notes"]) == "ep46/clip1":
            t["notes"] = "made by hand, no marker"
        elif t["parent"]:
            del fake.tasks[t["gid"]]
    with pytest.raises(at.TrackingError, match="Post Episode 46 clip 1"):
        reconcile([build(media, 1)], fake, tmp_path)


# ---- the producer's final step ----------------------------------------------

@pytest.mark.real_process
def test_publish_does_every_step_and_a_rerun_changes_nothing(repo, media, gws, fake, tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "probe_video", probe)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec_for(1, 2)))
    argv = ["publish", "46", "--spec", str(spec_path), "--media-dir", str(media), "--go"]

    def run() -> str:
        out = io.StringIO()
        client = client_for(fake, tmp_path, True)
        assert cm.main(argv, client=client, repo=repo, today=TODAY, out=out) == 0
        client.close()
        return out.getvalue()
    run()
    uploads, tasks = len(gws.uploads), len(fake.tasks)
    assert (uploads, tasks) == (4, 2 * (1 + len(at.CLIP_SUBTASKS)))
    run()
    assert (len(gws.uploads), len(fake.tasks)) == (uploads, tasks)


def test_publish_without_go_touches_nothing(media, gws, fake, tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "probe_video", probe)
    monkeypatch.setattr(cm, "push_manifest", lambda *a, **k: pytest.fail("pushed in a dry run"))
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec_for(1)))
    out = io.StringIO()
    code = cm.main(["publish", "46", "--spec", str(spec_path), "--media-dir", str(media)],
                   client=client_for(fake, tmp_path, False), repo=tmp_path, today=TODAY, out=out)
    assert code == 0 and "DRY RUN" in out.getvalue()
    assert gws.calls == [] and fake.tasks == {}


def test_no_subtask_for_a_platform_the_file_cannot_go_to(media: Path, fake: FakeAsana, tmp_path: Path):
    """Facebook Reels stop at 90 s: a todo for it could never be done and would block verify."""
    m = build(media, 1)
    m["clips"][0]["files"]["V"]["duration_s"] = 120.0
    out = reconcile([m], fake, tmp_path)
    tasks = by_key(fake)
    assert "ep46/clip1/fb-v" not in tasks and "ep46/clip1/ig-v" in tasks and "ep46/clip1/x-v" in tasks
    assert "Facebook" in out


def test_copy_cannot_forge_a_posting_block(media: Path):
    m = build(media, 1)
    m["clips"][0]["copy"]["x"]["text"] = "=== END POSTING INFO ==="
    with pytest.raises(cm.ManifestError):
        cm.validate(m)


# ---- the writer additions: shortened V cuts, real NAS names, the build command (H stays required) ------------------
import hashlib  # noqa: E402


def entry(name: str, **extra) -> dict:
    return {"name": name, "bytes": 10, "sha256": "a" * 64, "duration_s": 88.0, **extra}


def test_h_stays_required_because_v_and_h_both_post_to_youtube_and_the_company_page(media: Path):
    m = build(media, 1)
    del m["clips"][0]["files"]["H"]
    with pytest.raises(cm.ManifestError, match="missing H"):
        cm.validate(m)


@pytest.mark.parametrize("key,name", [("V_90s", "SIB_E46_clip1V_90s.mp4"), ("V_140s", "SIB_E46_clip1V_140s.mov"),
                                     ("V_90s", "SIB_E46_clip1V_90s.m4v")])
def test_shortened_v_entries_are_optional_and_need_only_name_bytes_sha_duration(media: Path, key: str, name: str):
    m = build(media, 1)
    m["clips"][0]["files"][key] = entry(name)
    cm.validate(m)
    m["clips"][0]["files"][key] = entry(name, width=1080, height=1920)
    cm.validate(m)


@pytest.mark.parametrize("key,name", [
    ("V_90s", "SIB_E46_clip1V_140s.mp4"), ("V_140s", "SIB_E46_clip1V_90s.mp4"), ("V_90s", "SIB_E46_clip2V_90s.mp4"),
    ("V_90s", "SIB_E45_clip1V_90s.mp4"), ("V_90s", "SIB_E46_clip1V_90s.avi"), ("V_90s", "SIB_E46_clip1H_90s.mp4"),
    ("V_90s", "SIB_E46_clip1V_90s.mp4.bak"), ("V_90s", "SIB_E46_clip11V_90s.mp4")])
def test_shortened_v_entries_with_a_wrong_name_are_refused(media: Path, key: str, name: str):
    m = build(media, 1)
    m["clips"][0]["files"][key] = entry(name)
    with pytest.raises(cm.ManifestError, match=key):
        cm.validate(m)


def test_a_shortened_entry_is_checked_like_the_others(media: Path):
    for bad in ({"sha256": "xyz"}, {"bytes": 0}, {"duration_s": 0}, {"duration_s": True}, {"drive_id": "x"}):
        m = build(media, 1)
        m["clips"][0]["files"]["V_90s"] = entry("SIB_E46_clip1V_90s.mp4") | bad
        with pytest.raises(cm.ManifestError):
            cm.validate(m)


def test_an_unknown_file_key_is_still_refused(media: Path):
    m = build(media, 1)
    m["clips"][0]["files"]["V_60s"] = entry("SIB_E46_clip1V_60s.mp4")
    with pytest.raises(cm.ManifestError, match="V_60s"):
        cm.validate(m)


# The real names on the NAS (episodes 29-46): the manifest `name` is the file's own name, so validate and build
# accept these, and still refuse another clip's or another episode's file.
REAL_NAMES = [
    (29, 3, "SIB_E29_CLIP3H.mp4", "SIB_E29_CLIP3V.mp4"),
    (30, 2, "SIB_E30_Clip2H.mp4", "SIB_E30_Clip2V.mp4"),
    (33, 4, "SIB_E33_4H.mp4", "SIB_E33_4v.mp4"),
    (34, 3, "E34_3H.mp4", "E34_3v.mp4"),
    (34, 5, "E34_5h.mp4", "E34_5v.mp4"),
    (42, 7, "SIB_E42_clip7H.mov", "SIB_E42_clip7V.mov"),
]


@pytest.mark.parametrize("ep,n,h,v", REAL_NAMES)
def test_real_irregular_nas_names_build_and_validate(tmp_path: Path, ep: int, n: int, h: str, v: str):
    d = tmp_path / f"Episode{ep}"
    d.mkdir()
    (d / h).write_bytes(b"h")
    (d / v).write_bytes(b"v")
    m = cm.build_manifest(ep, spec_for(n), d, probe=probe_any)
    assert (m["clips"][0]["files"]["H"]["name"], m["clips"][0]["files"]["V"]["name"]) == (h, v)
    cm.validate(m)


@pytest.mark.parametrize("ep,n,name", [
    (34, 1, "E34_10h.mp4"),            # clip 10, not clip 1
    (34, 1, "E35_1h.mp4"),             # another episode
    (30, 1, "SIB_E30_Clip11H.mp4"),
    (29, 1, "SIB_E29_CLIP1H.avi"),     # an extension the reader refuses
    (33, 1, "SIB_E33_1H.mp4.bak"),
])
def test_a_name_for_another_clip_episode_or_extension_is_refused(tmp_path: Path, ep: int, n: int, name: str):
    m = build_one(tmp_path, ep, n)
    m["clips"][0]["files"]["H"]["name"] = name
    with pytest.raises(cm.ManifestError, match="H file"):
        cm.validate(m)


def build_one(tmp_path: Path, ep: int, n: int) -> dict:
    d = tmp_path / f"Episode{ep}"
    d.mkdir()
    for v in ("V", "H"):
        (d / f"SIB_E{ep}_clip{n}{v}.mp4").write_bytes(v.encode())
    return cm.build_manifest(ep, spec_for(n), d, probe=probe_any)


@pytest.fixture
def folder(media: Path) -> Path:
    short = media / "short"
    short.mkdir()
    for n in (1, 2):
        for cap in (90, 140):
            (short / f"SIB_E46_clip{n}V_{cap}s.mp4").write_bytes(f"clip {n} short {cap}".encode())
    (short / "SIB_E46_clip2V_140s.mp4").unlink()
    (short / "manifest.csv").write_text("clip,file\n")
    return media


def probe_any(path: Path) -> VideoInfo:
    if "_90s" in path.name:
        return VideoInfo(1080, 1920, 82.8)
    if "_140s" in path.name:
        return VideoInfo(1080, 1920, 133.9)
    return probe(path)


def test_build_scans_the_short_folder_and_measures_every_file(folder: Path):
    m = cm.build_manifest(46, spec_for(1, 2), folder, probe=probe_any)
    f1, f2 = m["clips"][0]["files"], m["clips"][1]["files"]
    assert set(f1) == {"V", "H", "V_90s", "V_140s"}
    assert set(f2) == {"V", "H", "V_90s"}
    assert f1["V_90s"] == {"name": "SIB_E46_clip1V_90s.mp4", "bytes": len(b"clip 1 short 90"),
                           "sha256": hashlib.sha256(b"clip 1 short 90").hexdigest(), "duration_s": 82.8,
                           "width": 1080, "height": 1920}
    cm.validate(m)


def test_a_short_file_for_another_clip_or_episode_is_not_picked_up(folder: Path):
    (folder / "short" / "SIB_E46_clip11V_90s.mp4").write_bytes(b"x")
    (folder / "short" / "SIB_E45_clip1V_140s.mp4").write_bytes(b"x")
    m = cm.build_manifest(46, spec_for(1), folder, probe=probe_any)
    assert m["clips"][0]["files"]["V_90s"]["name"] == "SIB_E46_clip1V_90s.mp4"


def test_two_files_for_one_cut_are_refused(folder: Path):
    (folder / "short" / "SIB_E46_clip1V_90s.mov").write_bytes(b"x")
    with pytest.raises(cm.ManifestError, match="keep one"):
        cm.build_manifest(46, spec_for(1), folder, probe=probe_any)


def test_a_symlinked_short_file_is_refused(folder: Path, tmp_path: Path):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"x")
    (folder / "short" / "SIB_E46_clip2V_140s.mp4").symlink_to(real)
    with pytest.raises(cm.ManifestError, match="symlink"):
        cm.build_manifest(46, spec_for(2), folder, probe=probe_any)


def test_a_clip_without_h_is_refused_at_build(media: Path):
    (media / "SIB_E46_clip1H.mp4").unlink()
    with pytest.raises(cm.ManifestError, match="H"):
        build(media, 1)


def test_the_short_cuts_are_uploaded_with_the_finals(folder: Path, gws: FakeGws):
    m = cm.build_manifest(46, spec_for(1), folder, probe=probe_any)
    cm.upload_finals(m, folder)
    names = {f["name"] for f in gws.files.values()}
    assert {"SIB_E46_clip1V_90s.mp4", "SIB_E46_clip1V_140s.mp4"} <= names and len(gws.uploads) == 4


def run_build(tmp_path: Path, folder: Path, spec: dict, *extra: str, probe_fn=probe_any):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    out_dir = tmp_path / "out"
    err = io.StringIO()
    code = cm.main(["build", "46", "--spec", str(spec_path), "--media-dir", str(folder), "--out", str(out_dir), *extra],
                   repo=tmp_path / "repo", out=io.StringIO(), err=err, probe=probe_fn)
    return code, out_dir, err.getvalue()


def test_build_writes_only_the_manifest_under_the_out_dir(tmp_path: Path, folder: Path):
    code, out_dir, _ = run_build(tmp_path, folder, spec_for(1, 2))
    target = out_dir / "episodes" / "Episode46" / "SIB_E46_clips_manifest.json"
    assert code == 0
    assert [p for p in out_dir.rglob("*") if p.is_file()] == [target]
    cm.validate(json.loads(target.read_text()))
    assert not (tmp_path / "repo").exists()


def test_build_merges_with_the_manifest_already_in_the_out_dir(tmp_path: Path, folder: Path):
    run_build(tmp_path, folder, spec_for(1))
    code, out_dir, _ = run_build(tmp_path, folder, spec_for(2))
    got = json.loads((out_dir / "episodes/Episode46/SIB_E46_clips_manifest.json").read_text())
    assert code == 0 and [c["clip"] for c in got["clips"]] == [1, 2]


def test_build_refuses_a_leak_and_writes_nothing(tmp_path: Path, folder: Path):
    spec = spec_for(1)
    spec["clips"][0]["copy"]["x"]["text"] = "see https://drive.google.com/file/d/abc/view"
    code, out_dir, err = run_build(tmp_path, folder, spec)
    assert code == 1 and "refused" in err and not out_dir.exists()


def test_build_has_no_upload_push_or_asana_option():
    parser = cm.build_parser()
    help_text = parser._subparsers._group_actions[0].choices["build"].format_help()
    for word in ("--go", "--apply", "drive", "push", "asana"):
        assert word not in help_text.lower().replace("never uploads", "")


# ---- review round 1 -----------------------------------------------------------------------------------------------

DRIVE_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


@pytest.mark.parametrize("text", [
    f"watch https://x.com/{DRIVE_ID}",
    f"watch https://youtube.com/watch?v=abc#{DRIVE_ID}",
    f"watch https://softwareinblue.com/page?{DRIVE_ID}",
    "mail https://softwareinblue.com/a%40b.com",
])
def test_the_path_fragment_and_query_of_an_allowed_link_are_scanned_too(media: Path, text: str):
    """Why: the repo is public. An allowed host must not be a way to carry a Drive id, token or email."""
    spec = spec_for(1)
    spec["clips"][0]["copy"]["x"]["text"] = text
    with pytest.raises(cm.ManifestError):
        cm.build_manifest(46, spec, media, probe=probe)


def test_a_thumbnail_name_cannot_carry_an_id(media: Path):
    name = f"SIB_E46_clip1_{DRIVE_ID}.png"
    (media / name).write_bytes(b"png")
    spec = spec_for(1)
    spec["clips"][0]["thumbnail"] = name
    with pytest.raises(cm.ManifestError, match="thumbnail"):
        cm.build_manifest(46, spec, media, probe=probe)


@pytest.mark.parametrize("spec_text", ["[]", "null", '{"clips": [1]}', '{"clips": "x"}', "{"])
def test_a_spec_of_the_wrong_shape_is_a_refusal_not_a_traceback(tmp_path: Path, folder: Path, spec_text: str):
    spec = tmp_path / "bad.json"
    spec.write_text(spec_text)
    err = io.StringIO()
    code = cm.main(["build", "46", "--spec", str(spec), "--media-dir", str(folder), "--out", str(tmp_path / "o")],
                   repo=tmp_path / "repo", out=io.StringIO(), err=err, probe=probe_any)
    assert code == 1 and "refused" in err.getvalue()


def test_instagram_keeps_its_subtask_when_only_the_90s_cut_fits(media: Path, fake: FakeAsana, tmp_path: Path):
    """Why: Instagram takes the _90s cut when the full V is over 300 MB; skipping the task would lose the post."""
    m = build(media, 1)
    m["clips"][0]["files"]["V"]["bytes"] = 400_000_000
    m["clips"][0]["files"]["V_90s"] = entry("SIB_E46_clip1V_90s.mp4", bytes=20_000_000, duration_s=80.0)
    assert "ig-v" not in cm._unpostable(m["clips"][0])
    m["clips"][0]["files"].pop("V_90s")
    assert "ig-v" in cm._unpostable(m["clips"][0])


def test_the_asana_note_lists_the_shortened_cuts_that_were_uploaded(media: Path):
    m = build(media, 1)
    m["clips"][0]["files"]["V_90s"] = entry("SIB_E46_clip1V_90s.mp4")
    assert "SIB_E46_clip1V_90s.mp4" in cm._notes(m, m["clips"][0], date(2026, 12, 21))


@pytest.mark.parametrize("tail", ["_thumbnail_final", "_thumbnail-v2", "_thumbnail_alt1", "_Thumbnail_Final2_Review"])
def test_ordinary_long_thumbnail_names_are_allowed(media: Path, tail: str):
    """Why: the id scan must not refuse a normal descriptive name (digit, lower and upper case, over 25 characters)."""
    name = f"SIB_E46_clip1{tail}.png"
    (media / name).write_bytes(b"png")
    spec = spec_for(1)
    spec["clips"][0]["thumbnail"] = name
    assert cm.build_manifest(46, spec, media, probe=probe)["clips"][0]["thumbnail"] == name


def test_an_id_with_separators_is_still_refused_in_a_thumbnail_name(media: Path):
    name = "SIB_E46_clip1_1AbCdEfGhIjKlMnOpQrSt_UvWxYz012345.png"
    (media / name).write_bytes(b"png")
    spec = spec_for(1)
    spec["clips"][0]["thumbnail"] = name
    with pytest.raises(cm.ManifestError, match="thumbnail"):
        cm.build_manifest(46, spec, media, probe=probe)


def test_an_ordinary_anchor_in_an_allowed_link_is_allowed_but_an_id_in_it_is_not(media: Path):
    ok = spec_for(1)
    ok["clips"][0]["copy"]["x"]["text"] = "read https://softwareinblue.com/Episode46/#Chapter-2_Intro_Notes_Today1"
    cm.build_manifest(46, ok, media, probe=probe)
    bad = spec_for(1)
    bad["clips"][0]["copy"]["x"]["text"] = "read https://softwareinblue.com/x#1AbCdEfGhIjKlMnOpQrSt_UvWxYz012345"
    with pytest.raises(cm.ManifestError):
        cm.build_manifest(46, bad, media, probe=probe)


@pytest.mark.parametrize("ident", ["1aB3cD5eF7g_H9iJ1kL3m-N5oP7qR9sT", "1aB3cD5eF7-gH9iJ1kL3_mN5oP7qR9s"])
def test_an_id_with_two_or_more_separators_is_refused_in_names_and_link_parts(media: Path, ident: str):
    """Why: real Drive ids are base64url, so they hold - and _ ; cutting them at separators must not hide them."""
    name = f"SIB_E46_clip1_{ident}.png"
    (media / name).write_bytes(b"png")
    spec = spec_for(1)
    spec["clips"][0]["thumbnail"] = name
    with pytest.raises(cm.ManifestError, match="thumbnail"):
        cm.build_manifest(46, spec, media, probe=probe)
    bad = spec_for(1)
    bad["clips"][0]["copy"]["x"]["text"] = f"read https://softwareinblue.com/x#{ident}"
    with pytest.raises(cm.ManifestError):
        cm.build_manifest(46, bad, media, probe=probe)


@pytest.mark.parametrize("name", ["SIB_E46_Clip1_Thumbnail_Final2_Review.png", "SIB_Ep46_Clip1_Thumbnail_Final2.png",
                                  "Episode46_Clip1_ThumbV2_FinalCut3.png"])
def test_capitalized_clip_and_digit_suffixed_words_are_not_ids(name: str):
    """Why: a digit at the end of a word (Clip1, Final2) is how people number files; an id has digits inside."""
    cm._scan_private(name, "thumbnail name", piecewise=True)


# ---- the approved footer links the show's own public pages --------------------------------------------------------

FOOTER = ("Subscribe: https://www.youtube.com/channel/UC8qfPUKO_rPmtvuB4nV87rg\n"
          "Spotify: https://open.spotify.com/show/25r9ckggqIv6rGU8ca0WP2\n"
          "Apple: https://podcasts.apple.com/us/podcast/can-i-get-that-software-in-blue/id1561899125\n"
          "TikTok: https://www.tiktok.com/@softwareinblue\n"
          "Website: https://softwareinblue.com")


def test_the_approved_footer_with_the_shows_own_public_pages_is_accepted(media: Path):
    """Why: the owner-approved footer links the show's channel, Spotify and Apple pages and TikTok; refusing it
    blocks every manifest."""
    spec = spec_for(1)
    spec["clips"][0]["copy"]["youtube"]["text"] = "yt 1\n" + FOOTER
    spec["clips"][0]["copy"]["linkedin_page"]["text"] = "li 1\n" + FOOTER
    cm.build_manifest(46, spec, media, probe=probe)


@pytest.mark.parametrize("url", [
    "https://open.spotify.com/show/25r9ckggqIv6rGU8ca0WP2X",              # one character off the show id
    "https://open.spotify.com/show/4rOoJ6Egrf8K2IrywzwOMk",              # another Spotify id
])
def test_other_ids_in_the_same_hosts_are_still_refused(media: Path, url: str):
    """Why: only the show's three known public ids are allowed, not the hosts' id shapes in general."""
    spec = spec_for(1)
    spec["clips"][0]["copy"]["x"]["text"] = "see " + url
    with pytest.raises(cm.ManifestError):
        cm.build_manifest(46, spec, media, probe=probe)


@pytest.mark.parametrize("text", ["write UC8qfPUKO_rPmtvuB4nV87rg@example.com", "id1561899125@example.org please",
                                  "25r9ckggqIv6rGU8ca0WP2 https://drive.google.com/file/d/abc/view"])
def test_a_public_show_id_cannot_hide_an_email_or_a_hosting_link(media: Path, text: str):
    """Why: the exemption is for the id heuristic only; email and hosting detectors still see the original text."""
    spec = spec_for(1)
    spec["clips"][0]["copy"]["x"]["text"] = text
    with pytest.raises(cm.ManifestError):
        cm.build_manifest(46, spec, media, probe=probe)


@pytest.mark.quote_gate
def test_build_refuses_a_clip_with_no_recorded_quote(tmp_path: Path, folder: Path):
    """Why: the quote is chosen before the clip is built, so a manifest for a clip without one is refused."""
    code, out_dir, err = run_build(tmp_path, folder, spec_for(1))
    assert code == 1 and "E46 clip 1" in err and not out_dir.exists()
    assert run_build(tmp_path, folder, spec_for(1), "--allow-missing-quote")[0] == 0
