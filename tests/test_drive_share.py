"""Drive hosting: the share gate, the account chain, the ledger, expected-metadata checks, Drive-only clips, the probe.

Why: a share makes a file public for good, so it must need a person, be recorded with the account that made it, never
be repeated, and never apply to a file that changed since the person approved it. The probe is the only check that the
link Buffer will fetch is a video and not an HTML page.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Optional

import httpx
import pytest

from scripts.podcast_lib import clip_files, drive_share, human_gate
from scripts.podcast_lib.drive_share import DIRECT_URL, HOST_FOLDER_ID, DriveError
from tests.buffer_fakes import FakeGws

REAL_GWS = drive_share._gws  # the autouse guard replaces the module attribute; these tests exercise the real one
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def gws(monkeypatch, tmp_path):
    fake = FakeGws()
    monkeypatch.setattr(drive_share, "_gws", fake)
    monkeypatch.setattr(drive_share, "LEDGER_PATH", tmp_path / "cfg" / "sib-buffer" / "shares.json")
    monkeypatch.delenv("SIB_RELEASE_CHILD", raising=False)
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.delenv(drive_share.GWS_CONFIGS_ENV, raising=False)
    monkeypatch.setattr(drive_share, "_drive_meta", lambda fid: {k: v for k, v in fake.files[fid].items()
                                                                if k not in ("parents", "trashed")})
    monkeypatch.setattr(drive_share, "_scheduled_refs", lambda fid: [])  # Buffer is never asked here
    monkeypatch.setattr(drive_share, "verify_playable", lambda url, **kw: {"ok": True})  # no network here
    return fake


def person(monkeypatch, present: bool) -> None:
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: present)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: present)


def _ledger() -> list[dict]:
    return json.loads(drive_share.LEDGER_PATH.read_text())


# ---- the gate ------------------------------------------------------------------------------------

def test_sharing_is_refused_without_a_person_and_nothing_reaches_drive(gws, monkeypatch):
    person(monkeypatch, False)
    with pytest.raises(human_gate.HumanGateError):
        drive_share.share("file-1")
    assert gws.calls == []


def test_shared_url_is_gated_before_any_drive_call(gws, monkeypatch, tmp_path):
    """Why: the gate is the first thing, so an unattended run cannot even create a folder or upload."""
    person(monkeypatch, False)
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"v")
    with pytest.raises(human_gate.HumanGateError):
        drive_share.shared_url(local, 46)
    assert gws.calls == []


# ---- sharing: permission body, idempotence, the account chain, the ledger -----------------------

def test_a_share_is_anyone_with_the_link_reader_with_discovery_off(gws, monkeypatch):
    person(monkeypatch, True)
    gws.add("SIB_E46_clip1V.mov", "f1", file_id="file-1")
    shared = drive_share.share("file-1")
    assert shared.url == DIRECT_URL.format(id="file-1")
    assert gws.permission_bodies == [{"role": "reader", "type": "anyone", "allowFileDiscovery": False}]


def test_a_second_share_of_the_same_file_creates_no_second_permission(gws, monkeypatch):
    person(monkeypatch, True)
    drive_share.share("file-1")
    drive_share.share("file-1")
    assert gws.count("permissions", "create") == 1


def test_the_gmail_account_is_tried_first_and_recorded(gws, monkeypatch, capsys):
    person(monkeypatch, True)
    drive_share.share("file-1")
    assert gws.accounts_used[-1] == "gws-gmail-ctindel"
    assert _ledger()[0]["account"] == "gws-gmail-ctindel"
    assert "shared file-1 via account gws-gmail-ctindel" in capsys.readouterr().err


def test_a_permission_refusal_moves_to_the_next_account_only_with_the_flag(gws, monkeypatch, capsys):
    person(monkeypatch, True)
    gws.denied_accounts = {"gws-gmail-ctindel"}
    drive_share.share("file-1", allow_fallback=True)
    err = capsys.readouterr().err
    assert "gws-gmail-ctindel cannot share this file; falling back to gws-elastic-ctindel" in err
    assert "via account gws-elastic-ctindel" in err
    assert _ledger()[0]["account"] == "gws-elastic-ctindel"


def test_a_refusal_by_the_first_account_is_not_retried_without_the_flag(gws, monkeypatch):
    """Why (CR-M5/H): silently moving to the elastic account is a choice the person must make, not the tool."""
    person(monkeypatch, True)
    gws.denied_accounts = {"gws-gmail-ctindel"}
    with pytest.raises(DriveError, match="--allow-fallback-account"):
        drive_share.share("file-1")
    assert [a for a in gws.accounts_used if a] == ["gws-gmail-ctindel"]
    assert _ledger()[0]["permission_id"] is None and gws.public == set()


def test_the_approval_names_the_account_that_will_share(gws, monkeypatch):
    seen = []
    monkeypatch.setattr(drive_share.outbound, "require_approval", lambda action: seen.append(action))
    drive_share.share("file-1")
    assert "via gws account gws-gmail-ctindel" in seen[0]


def test_a_refusal_on_every_account_is_loud_and_names_the_owner_fix(gws, monkeypatch):
    person(monkeypatch, True)
    gws.denied_accounts = {"gws-gmail-ctindel", "gws-elastic-ctindel"}
    with pytest.raises(DriveError, match="owner must allow editors to share"):
        drive_share.share("file-1")
    assert _ledger()[0]["permission_id"] is None  # the write-ahead entry is kept, visibly unshared


def test_a_non_permission_error_is_not_retried_on_another_account(gws, monkeypatch):
    person(monkeypatch, True)
    gws.fail_on = "permissions create"  # "boom": not a permission error
    with pytest.raises(DriveError):
        drive_share.share("file-1")
    assert [a for a in gws.accounts_used if a] == ["gws-gmail-ctindel"]


def test_the_account_chain_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv(drive_share.GWS_CONFIGS_ENV, "gws-elastic-ctindel")
    assert drive_share.gws_accounts() == ["gws-elastic-ctindel"]
    monkeypatch.delenv(drive_share.GWS_CONFIGS_ENV)
    assert drive_share.gws_accounts() == ["gws-gmail-ctindel", "gws-elastic-ctindel"]


def test_unshare_uses_the_account_that_made_the_permission(gws, monkeypatch):
    person(monkeypatch, True)
    gws.denied_accounts = {"gws-gmail-ctindel"}
    drive_share.share("file-1", allow_fallback=True)
    drive_share.unshare("file-1")
    assert gws.deleted and gws.deleted[0]["account"] == "gws-elastic-ctindel"
    assert gws.deleted[0]["params"] == {"fileId": "file-1", "permissionId": "perm-file-1"}
    assert _ledger() == []


def test_unshare_refuses_a_ledger_entry_with_no_account(gws, monkeypatch):
    drive_share.LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    drive_share.LEDGER_PATH.write_text(json.dumps([{"file_id": "file-1", "permission_id": "p", "url": "u"}]))
    drive_share.LEDGER_PATH.chmod(0o600)
    with pytest.raises(DriveError, match="does not say which account"):
        drive_share.unshare("file-1")
    assert gws.deleted == []


def test_unshare_of_an_unknown_file_is_a_drive_error_not_a_key_error(gws):
    with pytest.raises(DriveError, match="no recorded share"):
        drive_share.unshare("nope-id")


def test_a_bad_file_id_is_refused_before_it_reaches_a_command(gws):
    with pytest.raises(DriveError, match="not a Drive file id"):
        drive_share.direct_url("a'b")


def test_the_ledger_is_private_and_its_directory_is_0700(gws, monkeypatch):
    person(monkeypatch, True)
    drive_share.share("file-1")
    assert stat.S_IMODE(drive_share.LEDGER_PATH.stat().st_mode) == 0o600
    assert stat.S_IMODE(drive_share.LEDGER_PATH.parent.stat().st_mode) == 0o700


def test_a_write_ahead_entry_exists_before_drive_answers(gws, monkeypatch):
    person(monkeypatch, True)
    gws.fail_on = "permissions create"
    with pytest.raises(DriveError):
        drive_share.share("file-1")
    entry = _ledger()[0]
    assert entry["file_id"] == "file-1" and entry["permission_id"] is None


def test_a_share_checks_the_approved_size_md5_and_modified_time_first(gws, monkeypatch):
    """Why: the approval showed one file. If it changed since, nothing is made public."""
    person(monkeypatch, True)
    gws.add("SIB_E46_clip1V.mov", "f1", file_id="file-1", size=10, md5="aaa", owned=False)
    gws.files["file-1"]["modifiedTime"] = "2026-12-01T00:00:00Z"
    expect = {"size": "10", "md5Checksum": "aaa", "modifiedTime": "2026-12-01T00:00:00Z"}
    gws.files["file-1"]["md5Checksum"] = "CHANGED"
    with pytest.raises(DriveError, match="changed since the approval"):
        drive_share.share("file-1", expect=expect)
    assert gws.count("permissions", "create") == 0


# ---- folders and uploads ---------------------------------------------------------------------------

def test_the_episode_folder_is_looked_up_before_it_is_created(gws, monkeypatch):
    person(monkeypatch, True)
    assert drive_share.ensure_episode_folder(46, create=True)
    assert gws.count("files", "create") == 1
    again = drive_share.ensure_episode_folder(46, create=True)
    assert again == drive_share.ensure_episode_folder(46, create=False)
    assert gws.count("files", "create") == 1


def test_a_quote_in_a_name_is_escaped_in_the_drive_query(gws):
    drive_share._find_one(HOST_FOLDER_ID, "it's\\odd.mov")
    q = json.loads(gws.calls[-1][gws.calls[-1].index("--params") + 1])["q"]
    assert "name = 'it\\'s\\\\odd.mov'" in q


def test_an_existing_upload_is_reused_only_when_size_md5_and_owner_match(gws, monkeypatch, tmp_path):
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"same bytes")
    md5 = hashlib.md5(b"same bytes").hexdigest()
    gws.add("SIB_E46_clip1V.mov", "folder", file_id="drive-existing", size=len(b"same bytes"), md5=md5)
    assert drive_share.ensure_uploaded(local, "folder") == "drive-existing"
    assert gws.count("--upload") == 0


def test_an_existing_file_that_differs_is_a_drive_error_not_reused(gws, tmp_path):
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"new bytes")
    gws.add("SIB_E46_clip1V.mov", "folder", file_id="drive-old", size=3, md5="0" * 32)
    with pytest.raises(DriveError, match="not this file"):
        drive_share.ensure_uploaded(local, "folder")


def test_an_existing_file_owned_by_someone_else_is_not_reused_for_a_local_upload(gws, tmp_path):
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"x")
    gws.add("SIB_E46_clip1V.mov", "folder", file_id="drive-other", size=1,
            md5=hashlib.md5(b"x").hexdigest(), owned=False)
    with pytest.raises(DriveError, match="not this file"):
        drive_share.ensure_uploaded(local, "folder")


def test_a_new_file_is_uploaded_with_the_mime_of_its_extension_and_a_scaled_timeout(gws, tmp_path, monkeypatch):
    local = tmp_path / "SIB_E46_clip1H.webm"
    local.write_bytes(b"w" * 1024)
    drive_share.ensure_uploaded(local, "folder")
    call = gws.calls[-1]
    assert call[call.index("--upload-content-type") + 1] == "video/webm"
    assert drive_share.upload_timeout(1024 ** 3) > drive_share.GWS_TIMEOUT_S


def test_an_upload_of_a_container_buffer_does_not_take_is_refused_before_gws(gws, tmp_path):
    local = tmp_path / "SIB_E46_clip1H.mxf"
    local.write_bytes(b"x")
    with pytest.raises(clip_files.ClipFileError, match="needs transcoding"):
        drive_share.ensure_uploaded(local, "folder")
    assert gws.calls == []


def test_shared_url_uploads_and_shares_once_and_reuses_the_link(gws, monkeypatch, tmp_path):
    person(monkeypatch, True)
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"clip")
    url1 = drive_share.shared_url(local, 46)
    url2 = drive_share.shared_url(local, 46)
    assert url1 == url2 and gws.count("--upload") == 1 and gws.count("permissions", "create") == 1


def test_a_missing_local_file_is_a_drive_error_before_any_call(gws, monkeypatch, tmp_path):
    person(monkeypatch, True)
    with pytest.raises(DriveError, match="missing"):
        drive_share.ensure_uploaded(tmp_path / "SIB_E46_clip1V.mov", "folder")


# ---- clip refs: local first, then Drive-only --------------------------------------------------------

def test_a_local_clip_is_preferred_and_described_with_its_md5(gws, monkeypatch, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "SIB_E46_clip1V.mov").write_bytes(b"local")
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: media)
    ref = drive_share.clip_ref(46, 1, "V")
    assert ref.local == media / "SIB_E46_clip1V.mov" and ref.drive_id is None
    assert ref.md5 == hashlib.md5(b"local").hexdigest()


def test_with_no_local_file_the_drive_copy_is_used_without_any_upload(gws, monkeypatch, tmp_path):
    media = tmp_path / "empty"
    media.mkdir()
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: media)
    folder = gws.add("Episode42", HOST_FOLDER_ID, file_id="folder42", mime=drive_share.FOLDER_MIME)
    assert folder == "folder42"
    fid = gws.add("SIB_E42_clip11H.mov", "folder42", file_id="drive-h", size=142_000_000, md5="m" * 32)
    ref = drive_share.clip_ref(42, 11, "H")
    assert ref.local is None and ref.drive_id == fid and ref.size == 142_000_000
    assert gws.count("--upload") == 0


def test_drive_only_lookup_accepts_any_video_extension_by_name_and_refuses_two(gws, monkeypatch, tmp_path):
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    gws.add("Episode42", HOST_FOLDER_ID, file_id="folder42", mime=drive_share.FOLDER_MIME)
    gws.add("SIB_E42_clip11V.webm", "folder42", file_id="a", size=10, mime="video/webm")
    assert drive_share.clip_ref(42, 11, "V").drive_id == "a"
    gws.add("SIB_E42_clip11V.mp4", "folder42", file_id="b", size=10, mime="video/mp4")
    with pytest.raises(clip_files.ClipFileError, match="2 Drive files match"):
        drive_share.clip_ref(42, 11, "V")


def test_drive_only_refuses_a_file_over_one_gib(gws, monkeypatch, tmp_path):
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    gws.add("Episode42", HOST_FOLDER_ID, file_id="folder42", mime=drive_share.FOLDER_MIME)
    gws.add("SIB_E42_clip11V.mov", "folder42", file_id="big", size=clip_files.MAX_UPLOAD_BYTES + 1)
    with pytest.raises(clip_files.ClipFileError, match="at most"):
        drive_share.clip_ref(42, 11, "V")


def test_drive_only_with_no_episode_folder_fails_loud(gws, monkeypatch, tmp_path):
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    with pytest.raises(clip_files.ClipFileError, match="no Episode42 folder"):
        drive_share.clip_ref(42, 11, "V")


def test_a_drive_only_share_is_recorded_with_the_approved_metadata(gws, monkeypatch, tmp_path):
    person(monkeypatch, True)
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    gws.add("Episode42", HOST_FOLDER_ID, file_id="folder42", mime=drive_share.FOLDER_MIME)
    gws.add("SIB_E42_clip11H.mov", "folder42", file_id="drive-h", size=5, md5="m" * 32)
    ref = drive_share.clip_ref(42, 11, "H")
    assert drive_share.host_ref(ref, 42) == DIRECT_URL.format(id="drive-h")
    assert _ledger()[0]["expect"]["md5Checksum"] == "m" * 32


def test_video_info_for_a_drive_only_clip_comes_from_drive_metadata(gws, monkeypatch):
    ref = drive_share.ClipRef(name="SIB_E42_clip11V.mov", size=1, md5=None, modified=None, drive_id="x1")
    monkeypatch.setattr(drive_share, "_drive_meta", lambda fid: {"videoMediaMetadata": {
        "width": 1080, "height": 1920, "durationMillis": 42500}})
    info = drive_share.video_info(ref)
    assert (info.width, info.height, info.duration_s) == (1080, 1920, 42.5)


def test_video_info_without_metadata_or_a_local_file_fails_loud(gws, monkeypatch):
    ref = drive_share.ClipRef(name="SIB_E42_clip11V.mov", size=1, md5=None, modified=None, drive_id="x1")
    monkeypatch.setattr(drive_share, "_drive_meta", lambda fid: {})
    with pytest.raises(clip_files.FFProbeError, match="put the file here"):
        drive_share.video_info(ref)


# ---- gws runs: the config, the environment, the working directory ---------------------------------

class _Proc:
    returncode = 0
    stdout = "{}"
    stderr = ""


def test_gws_runs_with_the_gmail_config_and_only_the_allowed_environment(monkeypatch):
    seen: dict = {}

    def run(argv, **kw):
        seen.update(kw)
        return _Proc()
    monkeypatch.setattr(drive_share.subprocess, "run", run)
    monkeypatch.setenv("BUFFER_API_KEY", "bfr-secret")
    monkeypatch.delenv(drive_share.GWS_CONFIGS_ENV, raising=False)
    REAL_GWS(["drive", "files", "list"])
    assert seen["env"]["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"].endswith("gws-gmail-ctindel")
    assert "BUFFER_API_KEY" not in seen["env"]


def test_gws_runs_in_a_scratch_directory_never_the_repo(monkeypatch):
    """Why: `gws permissions delete` writes a download.html into its working directory. It must not be the repo."""
    seen: dict = {}

    def run(argv, **kw):
        seen["cwd"] = kw["cwd"]
        return _Proc()
    monkeypatch.setattr(drive_share.subprocess, "run", run)
    REAL_GWS(["drive", "permissions", "delete"])
    assert Path(seen["cwd"]).resolve() != REPO
    assert not Path(seen["cwd"]).exists()  # the scratch directory is removed after the call


def test_gws_can_run_in_a_given_directory_for_a_relative_upload(monkeypatch, tmp_path):
    """Why: gws accepts --upload only for a path inside its working directory, so the asset sync runs an upload in the
    file's own folder. The default stays the scratch directory; a caller may name its own."""
    seen: dict = {}

    def run(argv, **kw):
        seen["cwd"] = kw["cwd"]
        return _Proc()
    monkeypatch.setattr(drive_share.subprocess, "run", run)
    REAL_GWS(["drive", "files", "create"], cwd=tmp_path)
    assert Path(seen["cwd"]) == tmp_path


def test_gws_scratch_output_never_lands_in_the_repo(monkeypatch):
    def run(argv, **kw):
        Path(kw["cwd"], "download.html").write_text("<html>stray</html>")  # what gws does on delete
        return _Proc()
    monkeypatch.setattr(drive_share.subprocess, "run", run)
    before = {p.name for p in REPO.iterdir()}
    REAL_GWS(["drive", "permissions", "delete"])
    assert "download.html" not in {p.name for p in REPO.iterdir()} - before


# ---- probe: the link must return video/*, never HTML ----------------------------------------------

def _probe(response: httpx.Response) -> dict:
    return drive_share.probe("https://drive.usercontent.google.com/download?id=x&export=download&confirm=t",
                             transport=httpx.MockTransport(lambda request: response))


def test_a_video_response_passes_the_probe_and_reports_length_and_filename():
    r = _probe(httpx.Response(206, headers={"content-type": "video/quicktime", "content-range": "bytes 0-1023/9000",
                                            "content-length": "1024",
                                            "content-disposition": 'attachment; filename="SIB_E42_clip11H.mov"'},
                              content=b"\x00\x00\x00\x14ftypqt  "))
    assert r["ok"] is True and r["content_type"] == "video/quicktime" and r["html_instead_of_video"] is False
    assert r["content_length"] == "1024" and r["filename"] == "SIB_E42_clip11H.mov"


def test_a_drive_html_interstitial_fails_the_probe_even_with_a_200():
    r = _probe(httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              content=b"<!DOCTYPE html><html>Google Drive can't scan this file for viruses</html>"))
    assert r["ok"] is False and r["html_instead_of_video"] is True


def test_a_non_video_binary_fails_the_probe():
    r = _probe(httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=b"abc"))
    assert r["ok"] is False


def test_the_probe_prints_no_body_only_metadata():
    r = _probe(httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"SECRETBODY"))
    assert "SECRETBODY" not in json.dumps(r)


def test_the_probe_reads_only_the_first_chunk():
    """Why: a probe is a check, not a download. It must not pull a multi-GB file."""
    chunks: list[bytes] = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for i in range(100):
                chunks.append(b"x" * 16)
                yield b"x" * 16

    def handler(request):
        return httpx.Response(206, headers={"content-type": "video/mp4"}, stream=Stream())
    drive_share.probe("https://drive.usercontent.google.com/download?id=x", transport=httpx.MockTransport(handler))
    assert len(chunks) <= 1


def test_a_drive_only_mkv_is_refused_as_needing_transcoding(gws, monkeypatch, tmp_path):
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    gws.add("Episode42", HOST_FOLDER_ID, file_id="folder42", mime=drive_share.FOLDER_MIME)
    gws.add("SIB_E42_clip11V.mkv", "folder42", file_id="m", size=10, mime="video/x-matroska")
    with pytest.raises(clip_files.ClipFileError, match="needs transcoding"):
        drive_share.clip_ref(42, 11, "V")


# ---- the publish path: approved bytes, verify before trust, playable check, the failure hint ---------------

REAL_VERIFY = drive_share.verify_playable  # captured before the fixture stubs it
REAL_BUFFER_CLIENT = drive_share.bc.BufferClient
HTML = httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                      content=b"<!DOCTYPE html><html>can't scan this file for viruses</html>")


def test_a_recorded_share_is_checked_against_the_approval_before_the_ledger_is_trusted(gws, monkeypatch):
    """Why (CR-M3): a changed file must be refused even when the ledger already says it is shared."""
    person(monkeypatch, True)
    gws.add("SIB_E46_clip1V.mov", "f1", file_id="file-1", size=10, md5="aaa", owned=False)
    drive_share.share("file-1")
    gws.files["file-1"]["md5Checksum"] = "CHANGED"
    lists_before = gws.count("permissions", "list")
    with pytest.raises(DriveError, match="changed since the approval"):
        drive_share.share("file-1", expect={"md5Checksum": "aaa"})
    assert gws.count("permissions", "list") == lists_before  # refused before the ledger was even read


def test_a_recorded_share_whose_permission_is_gone_in_drive_is_a_loud_refusal(gws, monkeypatch):
    person(monkeypatch, True)
    drive_share.share("file-1")
    gws.public.clear()
    with pytest.raises(DriveError, match="is gone in Drive"):
        drive_share.share("file-1")


def test_a_local_clip_changed_between_the_plan_and_the_host_is_refused_before_any_gws_call(gws, monkeypatch, tmp_path):
    """Why (CR-M1/SEC-M7): the approval showed one set of bytes. A changed file is never hosted."""
    person(monkeypatch, True)
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"approved bytes")
    ref = drive_share.ClipRef(name=local.name, size=local.stat().st_size,
                              md5=hashlib.md5(b"approved bytes").hexdigest(), modified=None, local=local)
    local.write_bytes(b"swapped after the plan!")
    with pytest.raises(DriveError, match="changed since the approval"):
        drive_share.host_ref(ref, 46)
    assert gws.calls == []


def test_an_upload_whose_stored_md5_differs_is_not_shared(gws, monkeypatch, tmp_path):
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"bytes")
    monkeypatch.setattr(drive_share, "_drive_meta", lambda fid: {"md5Checksum": "0" * 32})
    with pytest.raises(DriveError, match="not shared"):
        drive_share.ensure_uploaded(local, "folder")
    assert gws.count("permissions", "create") == 0


def test_a_probe_that_returns_html_stops_the_publish_before_any_post(gws, monkeypatch, tmp_path):
    """Why (CR-M2/E): Drive's interstitial is HTML. A post with that URL would never play."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return HTML
    with pytest.raises(DriveError, match="did not return a video"):
        REAL_VERIFY("https://drive.usercontent.google.com/download?id=abc&export=download",
                    transport=httpx.MockTransport(handler))
    assert len(seen) == 1


def test_host_ref_refuses_a_non_video_answer_after_sharing(gws, monkeypatch):
    person(monkeypatch, True)
    gws.add("SIB_E46_clip1V.mov", "f1", file_id="file-1", size=10, md5="m", owned=False)
    monkeypatch.setattr(drive_share, "verify_playable", REAL_VERIFY)
    monkeypatch.setattr(drive_share, "probe", lambda url, **kw: {"ok": False, "status": 200,
                                                                 "content_type": "text/html",
                                                                 "content_length": "", "html_instead_of_video": True})
    ref = drive_share.ClipRef(name="x.mov", size=10, md5="m", modified=None, drive_id="file-1")
    with pytest.raises(DriveError, match="did not return a video"):
        drive_share.host_ref(ref, 46)


def test_probe_refuses_any_host_other_than_the_drive_ones_before_a_request(monkeypatch):
    seen = []
    with pytest.raises(DriveError, match="probe fetches only https"):
        drive_share.probe("https://evil.example/video.mov",
                          transport=httpx.MockTransport(lambda r: seen.append(r) or HTML))
    with pytest.raises(DriveError, match="probe fetches only https"):
        drive_share.probe("http://drive.google.com/uc?id=x", transport=httpx.MockTransport(lambda r: HTML))
    assert seen == []


def test_a_redirect_to_another_host_is_refused_on_the_second_request(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if "drive.google.com" in str(request.url):
            return httpx.Response(302, headers={"location": "https://evil.example/steal.mov"})
        return httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"x")
    with pytest.raises(DriveError, match="probe fetches only https"):
        drive_share.probe("https://drive.google.com/uc?id=x", transport=httpx.MockTransport(handler))
    assert calls == ["https://drive.google.com/uc?id=x"]


def test_unshare_without_a_recorded_permission_removes_the_anyone_permission_with_its_own_account(gws, monkeypatch):
    person(monkeypatch, True)
    gws.public.add("file-9")  # Drive has an anyone-permission the ledger never recorded (its answer was lost)
    drive_share.unshare("file-9")
    assert gws.deleted == [{"account": "gws-gmail-ctindel",
                            "params": {"fileId": "file-9", "permissionId": "perm-file-9"}}]
    assert gws.public == set()


def test_unshare_refuses_when_buffer_cannot_be_asked_unless_i_know(gws, monkeypatch):
    person(monkeypatch, True)
    drive_share.share("file-1")
    monkeypatch.setattr(drive_share, "_scheduled_refs", lambda fid: None)
    with pytest.raises(DriveError, match="--i-know"):
        drive_share.unshare("file-1")
    assert gws.deleted == []
    drive_share.unshare("file-1", i_know=True)
    assert len(gws.deleted) == 1


def test_unshare_refuses_while_scheduled_posts_use_the_file(gws, monkeypatch):
    person(monkeypatch, True)
    drive_share.share("file-1")
    monkeypatch.setattr(drive_share, "_scheduled_refs", lambda fid: ["post-1"])
    with pytest.raises(DriveError, match="scheduled Buffer post"):
        drive_share.unshare("file-1")
    assert gws.deleted == []


def test_the_failure_hint_names_each_public_file_and_its_unshare_command():
    url = drive_share.DIRECT_URL.format(id="file-7")
    hint = drive_share.hint_after_failure([url])
    assert "file-7" in hint and "drive_share unshare file-7" in hint
    assert drive_share.hint_after_failure([]) == ""


def test_the_cli_turns_a_drive_error_into_exit_2_not_a_traceback(gws, monkeypatch, capsys):
    person(monkeypatch, True)
    assert drive_share._main(["unshare", "file-404"]) == 2
    assert "refused" in capsys.readouterr().err


def test_sweep_lists_only_entries_whose_posts_are_published_and_removes_nothing_on_a_dry_run(gws, monkeypatch, capsys):
    from tests.buffer_fakes import FakeBuffer, TEST_KEY
    person(monkeypatch, True)
    drive_share.share("file-1")
    url = drive_share.DIRECT_URL.format(id="file-1")
    fake = FakeBuffer()
    fake.posts = [{"id": "p1", "channelId": "c", "text": "t", "dueAt": "2031-01-01T10:00:00Z", "status": "sent",
                   "assets": [{"video": {"url": url}}]}]
    monkeypatch.setattr(drive_share.bc, "load_key", lambda *a, **k: TEST_KEY)
    monkeypatch.setattr(drive_share.bc, "BufferClient", lambda key, **kw: REAL_BUFFER_CLIENT(
        key, transport=fake.transport(), sleep=lambda s: None))
    assert drive_share.sweep() == ["file-1"]
    assert gws.deleted == [] and "dry run" in capsys.readouterr().out
    drive_share.sweep(apply=True)
    assert len(gws.deleted) == 1


# ---- a clip upload runs from the file's own folder with a relative path -------------------------------------------

def gws_upload_target(args: list[str], cwd: Optional[str]) -> Path:
    """The file gws would read for an --upload, or gws's own refusal. Seen with gws: an absolute --upload path, or one
    that resolves outside the working directory, is error[validation]; a value starting with '-' is read as a flag."""
    raw = args[args.index("--upload") + 1]
    if raw.startswith("-"):
        raise DriveError("gws drive files create failed: error[validation]: error: unexpected argument "
                         f"'{raw[:2]}' found")
    if cwd is None or os.path.isabs(raw):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{raw}' which is outside the current directory")
    base = Path(cwd).resolve()
    target = (base / raw).resolve()
    if not target.is_relative_to(base):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{target}' which is outside the current directory")
    if not target.is_file():
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}': no such file")
    return target


class GwsWithUploadRule(FakeGws):
    """FakeGws that enforces gws's --upload rule and records the working directory of every call. The bytes stored
    are the ones at the path gws would resolve, so a wrong path is caught by the md5 check as well."""

    def __init__(self) -> None:
        super().__init__()
        self.cwds: list[Optional[str]] = []
        self.uploads: list[tuple[list[str], Optional[str]]] = []  # (argv as drive_share sent it, cwd)

    def __call__(self, args, timeout=None, account=None, cwd=None):
        self.cwds.append(cwd)
        args = list(args)
        if "--upload" in args:
            self.uploads.append((list(args), cwd))
            i = args.index("--upload")
            args[i + 1] = str(gws_upload_target(args, cwd))
        return super().__call__(args, timeout=timeout, account=account)


@pytest.fixture
def rule_gws(monkeypatch):
    fake = GwsWithUploadRule()
    monkeypatch.setattr(drive_share, "_gws", fake)
    monkeypatch.setattr(drive_share, "_drive_meta", lambda fid: {k: v for k, v in fake.files[fid].items()
                                                                if k not in ("parents", "trashed")})
    return fake


def test_an_upload_names_its_file_relative_to_its_own_folder(rule_gws, tmp_path):
    """Why: gws accepts --upload only for a path inside its working directory, and refuses an absolute path. So the
    upload runs from the file's own folder and names the file ./<name>, the same rule the asset sync follows."""
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"clip bytes")
    drive_share.ensure_uploaded(local, "folder")
    (args, cwd), = rule_gws.uploads
    assert cwd == os.path.realpath(tmp_path)
    assert args[args.index("--upload") + 1] == "./SIB_E46_clip1V.mov"


def test_the_drive_copy_holds_the_bytes_of_the_local_clip(rule_gws, tmp_path):
    """Why: the relative path must reach the right file. The md5 Drive stores is checked against the local one before a
    clip is shared; the bytes checked here are the ones the relative path named."""
    local = tmp_path / "SIB_E46_clip1V.mov"
    local.write_bytes(b"the right bytes")
    file_id = drive_share.ensure_uploaded(local, "folder")
    assert rule_gws.files[file_id]["md5Checksum"] == hashlib.md5(b"the right bytes").hexdigest()


def test_a_clip_name_starting_with_a_dash_is_uploaded_as_a_path_not_a_flag(rule_gws, tmp_path):
    """Why: a bare -name is read by gws as a flag and refused. The ./ form makes it a path, so the clip uploads."""
    local = tmp_path / "-SIB_E46_clip1V.mov"
    local.write_bytes(b"dash")
    file_id = drive_share.ensure_uploaded(local, "folder")
    (args, _), = rule_gws.uploads
    assert args[args.index("--upload") + 1] == "./-SIB_E46_clip1V.mov"
    assert rule_gws.files[file_id]["name"] == "-SIB_E46_clip1V.mov"


def test_a_folder_reached_through_a_link_is_named_by_its_real_path(rule_gws, tmp_path):
    """Why: gws resolves the working directory and the file separately. Naming the real folder keeps both on one path,
    even when the folder is reached through a link (on macOS /var is a link to /private/var)."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "SIB_E46_clip1V.mov").write_bytes(b"linked")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    drive_share.ensure_uploaded(link / "SIB_E46_clip1V.mov", "folder")
    (args, cwd), = rule_gws.uploads
    assert cwd == os.path.realpath(real)
    assert args[args.index("--upload") + 1] == "./SIB_E46_clip1V.mov"


def test_calls_that_upload_nothing_keep_the_scratch_directory(rule_gws):
    """Why: only an upload needs a working directory of its own. A folder lookup or create runs in the scratch
    directory, so nothing is read from or written into the file tree by accident."""
    drive_share.ensure_episode_folder(46, create=True)
    assert rule_gws.cwds and all(cwd is None for cwd in rule_gws.cwds)


def test_the_upload_location_is_the_real_parent_and_a_dot_relative_name(tmp_path):
    """Why: one rule for every upload in the code base (the asset sync uses the same helper), tested without gws."""
    local = tmp_path / "SIB_E46_clip1V.mov"
    assert drive_share.upload_location(local) == (os.path.realpath(tmp_path), "./SIB_E46_clip1V.mov")

