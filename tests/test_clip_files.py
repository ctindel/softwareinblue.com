"""One helper finds a clip's video file: SIB_E<N>_clip<I>{V,H}.<allowed video ext>.

Why these rules: a clip file is uploaded to a public Drive link and then fetched by Buffer. A second file that
matches the same clip could be the wrong cut, so exactly one match is required. A symlink could point outside the
episode folder, so it is refused. Buffer takes only some containers, so anything else must be transcoded before
it is uploaded, and the check happens before any upload.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.podcast_lib import clip_files as cf


def _touch(d: Path, name: str, data: bytes = b"video") -> Path:
    p = d / name
    p.write_bytes(data)
    return p


def test_finds_the_one_file_for_each_allowed_extension(tmp_path: Path) -> None:
    for ext in cf.VIDEO_EXTS:
        d = tmp_path / ext
        d.mkdir()
        p = _touch(d, f"SIB_E46_clip1V.{ext}")
        assert cf.clip_file(d, 46, 1, "V") == p


def test_extension_match_is_case_insensitive_but_the_name_is_exact(tmp_path: Path) -> None:
    p = _touch(tmp_path, "SIB_E46_clip1H.MOV")
    assert cf.clip_file(tmp_path, 46, 1, "H") == p
    _touch(tmp_path, "sib_e46_clip2h.mov")  # wrong case in the name: not a clip file
    with pytest.raises(cf.ClipFileError):
        cf.clip_file(tmp_path, 46, 2, "H")


def test_clip_10_is_not_clip_1(tmp_path: Path) -> None:
    _touch(tmp_path, "SIB_E46_clip10V.mp4")
    with pytest.raises(cf.ClipFileError, match="no V file for clip 1 "):
        cf.clip_file(tmp_path, 46, 1, "V")


def test_no_file_fails_loud_and_names_what_was_expected(tmp_path: Path) -> None:
    with pytest.raises(cf.ClipFileError) as err:
        cf.clip_file(tmp_path, 46, 3, "H")
    assert "SIB_E46_clip3H" in str(err.value)


def test_two_files_for_one_variant_fail_and_name_both(tmp_path: Path) -> None:
    _touch(tmp_path, "SIB_E46_clip1V.mp4")
    _touch(tmp_path, "SIB_E46_clip1V.mov")
    with pytest.raises(cf.ClipFileError) as err:
        cf.clip_file(tmp_path, 46, 1, "V")
    assert "SIB_E46_clip1V.mov" in str(err.value) and "SIB_E46_clip1V.mp4" in str(err.value)


def test_a_symlink_is_refused_even_when_it_is_the_only_match(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.mp4"
    target.write_bytes(b"x")
    (tmp_path / "SIB_E46_clip1V.mp4").symlink_to(target)
    with pytest.raises(cf.ClipFileError, match="symlink"):
        cf.clip_file(tmp_path, 46, 1, "V")


def test_a_directory_with_the_clip_name_is_not_a_file(tmp_path: Path) -> None:
    (tmp_path / "SIB_E46_clip1V.mp4").mkdir()
    with pytest.raises(cf.ClipFileError, match="not a regular file"):
        cf.clip_file(tmp_path, 46, 1, "V")


def test_missing_episode_folder_fails_loud(tmp_path: Path) -> None:
    with pytest.raises(cf.ClipFileError, match="missing"):
        cf.clip_file(tmp_path / "nope", 46, 1, "V")


def test_buffer_format_check_refuses_containers_buffer_does_not_take(tmp_path: Path) -> None:
    ok = _touch(tmp_path, "a.mov")
    cf.require_buffer_format(ok)  # no error
    with pytest.raises(cf.ClipFileError, match="needs transcoding"):
        cf.require_buffer_format(_touch(tmp_path, "b.mxf"))


def test_mime_comes_from_the_extension() -> None:
    assert cf.mime_for(Path("x.mov")) == "video/quicktime"
    assert cf.mime_for(Path("x.MP4")) == "video/mp4"
    assert cf.mime_for(Path("x.webm")) == "video/webm"


def test_size_over_one_gib_is_refused_before_any_share(tmp_path: Path, monkeypatch) -> None:
    p = _touch(tmp_path, "big.mov", b"12345")
    monkeypatch.setattr(cf, "MAX_UPLOAD_BYTES", 4)
    with pytest.raises(cf.ClipFileError, match="at most"):
        cf.check_upload_size(p)
    monkeypatch.setattr(cf, "MAX_UPLOAD_BYTES", 5)
    assert cf.check_upload_size(p) == 5


class _Proc:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _ffprobe(width: int, height: int, duration: float):
    payload = json.dumps({"streams": [{"width": width, "height": height}], "format": {"duration": str(duration)}})

    def run(argv, **kwargs):
        assert argv[0] == "ffprobe"
        return _Proc(payload)
    return run


def test_probe_reads_duration_and_shape() -> None:
    info = cf.probe_video(Path("x.mov"), run=_ffprobe(1080, 1920, 42.5))
    assert (info.width, info.height, info.duration_s) == (1080, 1920, 42.5)


def test_missing_ffprobe_fails_loud() -> None:
    def run(argv, **kwargs):
        raise FileNotFoundError("ffprobe")
    with pytest.raises(cf.FFProbeError, match="not installed"):
        cf.probe_video(Path("x.mov"), run=run)


def test_unreadable_file_fails_loud() -> None:
    def run(argv, **kwargs):
        return _Proc("", 1, "Invalid data found")
    with pytest.raises(cf.FFProbeError, match="could not read"):
        cf.probe_video(Path("x.mov"), run=run)


def test_garbage_probe_output_fails_loud() -> None:
    def run(argv, **kwargs):
        return _Proc("not json")
    with pytest.raises(cf.FFProbeError):
        cf.probe_video(Path("x.mov"), run=run)


def test_probe_timeout_fails_loud() -> None:
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 60)
    with pytest.raises(cf.FFProbeError, match="timed out"):
        cf.probe_video(Path("x.mov"), run=run)


def test_probe_runs_with_a_scrubbed_environment(monkeypatch) -> None:
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return _Proc(json.dumps({"streams": [{"width": 1, "height": 2}], "format": {"duration": "1"}}))
    monkeypatch.setenv("BUFFER_API_KEY", "bfr-should-not-reach-ffprobe")
    cf.probe_video(Path("x.mov"), run=run)
    assert "BUFFER_API_KEY" not in seen["env"]


# ---- YouTube type: the rule the preview shows ---------------------------------------

def test_vertical_clip_under_three_minutes_is_a_short() -> None:
    kind, reason = cf.youtube_kind("V", cf.VideoInfo(1080, 1920, 120.0))
    assert kind == "short" and "180" in reason


def test_square_vertical_counts_as_vertical() -> None:
    kind, _ = cf.youtube_kind("V", cf.VideoInfo(1080, 1080, 60.0))
    assert kind == "short"


def test_vertical_clip_over_three_minutes_is_a_regular_video() -> None:
    kind, reason = cf.youtube_kind("V", cf.VideoInfo(1080, 1920, 200.0))
    assert kind == "regularVideo" and "180" in reason


def test_horizontal_file_is_always_a_regular_video_even_when_short() -> None:
    kind, reason = cf.youtube_kind("H", cf.VideoInfo(1920, 1080, 30.0))
    assert kind == "regularVideo" and "horizontal" in reason


def test_vertical_name_with_horizontal_shape_is_not_a_short() -> None:
    kind, _ = cf.youtube_kind("V", cf.VideoInfo(1920, 1080, 30.0))
    assert kind == "regularVideo"


def test_longer_than_fifteen_minutes_fails_loud() -> None:
    with pytest.raises(cf.ClipFileError, match="over Buffer regularVideo limit"):
        cf.youtube_kind("H", cf.VideoInfo(1920, 1080, 901.0))


def test_fifteen_minutes_exactly_is_allowed() -> None:
    kind, _ = cf.youtube_kind("H", cf.VideoInfo(1920, 1080, 900.0))
    assert kind == "regularVideo"
