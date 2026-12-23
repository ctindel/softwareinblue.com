"""Shared pytest fixtures for podcast post-processing tests."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def episode_dir(tmp_path: Path) -> Path:
    """Empty Episode99 dir under tmp_path."""
    d = tmp_path / "Episode99"
    d.mkdir()
    return d


@pytest.fixture
def episode_with_final(episode_dir: Path) -> Path:
    """Episode99 with a fake SIB_E99_Final.mp4."""
    (episode_dir / "SIB_E99_Final.mp4").write_bytes(b"fake mp4")
    return episode_dir


@pytest.fixture
def sample_transcript() -> dict:
    """Realistic-shape WhisperX output with two speakers, three segments."""
    return {
        "language": "en",
        "segments": [
            {
                "start": 0.0,
                "end": 2.5,
                "text": "Welcome to Software in Blue.",
                "speaker": "SPEAKER_00",
                "words": [
                    {"word": "Welcome", "start": 0.0, "end": 0.4, "speaker": "SPEAKER_00"},
                    {"word": "to", "start": 0.4, "end": 0.5, "speaker": "SPEAKER_00"},
                    {"word": "Software", "start": 0.5, "end": 1.0, "speaker": "SPEAKER_00"},
                    {"word": "in", "start": 1.0, "end": 1.1, "speaker": "SPEAKER_00"},
                    {"word": "Blue.", "start": 1.1, "end": 1.5, "speaker": "SPEAKER_00"},
                ],
            },
            {
                "start": 2.6,
                "end": 6.0,
                "text": "Today we're talking about Elasticsearch and vector search.",
                "speaker": "SPEAKER_00",
                "words": [
                    {"word": "Today", "start": 2.6, "end": 2.9, "speaker": "SPEAKER_00"},
                    {"word": "we're", "start": 2.9, "end": 3.2, "speaker": "SPEAKER_00"},
                    {"word": "talking", "start": 3.2, "end": 3.6, "speaker": "SPEAKER_00"},
                    {"word": "about", "start": 3.6, "end": 3.9, "speaker": "SPEAKER_00"},
                    {"word": "Elasticsearch", "start": 3.9, "end": 4.6, "speaker": "SPEAKER_00"},
                    {"word": "and", "start": 4.6, "end": 4.8, "speaker": "SPEAKER_00"},
                    {"word": "vector", "start": 4.8, "end": 5.2, "speaker": "SPEAKER_00"},
                    {"word": "search.", "start": 5.2, "end": 5.8, "speaker": "SPEAKER_00"},
                ],
            },
            {
                "start": 6.5,
                "end": 9.0,
                "text": "Great topic. ClickHouse also fits here.",
                "speaker": "SPEAKER_01",
                "words": [
                    {"word": "Great", "start": 6.5, "end": 6.8, "speaker": "SPEAKER_01"},
                    {"word": "topic.", "start": 6.8, "end": 7.2, "speaker": "SPEAKER_01"},
                    {"word": "ClickHouse", "start": 7.4, "end": 8.0, "speaker": "SPEAKER_01"},
                    {"word": "also", "start": 8.0, "end": 8.3, "speaker": "SPEAKER_01"},
                    {"word": "fits", "start": 8.3, "end": 8.6, "speaker": "SPEAKER_01"},
                    {"word": "here.", "start": 8.6, "end": 9.0, "speaker": "SPEAKER_01"},
                ],
            },
        ],
    }


@pytest.fixture
def transcript_json_file(tmp_path: Path, sample_transcript: dict) -> Path:
    p = tmp_path / "transcript.json"
    p.write_text(json.dumps(sample_transcript))
    return p


class YouTubeBrowserRefused(BaseException):
    """Raised by the guard. A BaseException, so no `except Exception` in the driver can turn it into a failure."""


@pytest.fixture(autouse=True)
def _no_real_youtube_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A test that reaches the real browser would create a profile and touch YouTube. Fail loudly instead.

    Every YouTube Studio path is redirected into tmp_path first, so even a leak cannot write under ~/.config.
    Tests that need the browser replace `youtube_studio._launch` themselves; this only catches the default.
    """
    from scripts.podcast_lib import youtube_studio

    def refuse(*args: object, **kwargs: object) -> None:
        raise YouTubeBrowserRefused("a test tried to open the real YouTube Studio browser")

    monkeypatch.setattr(youtube_studio, "_cloak_launch", refuse)
    monkeypatch.setattr(youtube_studio, "CONFIG_ROOT", tmp_path / "sib-youtube")
    monkeypatch.setattr(youtube_studio, "PROFILE_DIR", tmp_path / "sib-youtube" / "profile")
    monkeypatch.setattr(youtube_studio, "SNAPSHOT_ROOT", tmp_path / "sib-youtube" / "snapshots")


@pytest.fixture(autouse=True)
def no_live_buffer_or_drive(monkeypatch):
    """No test reaches live Buffer or Drive. Readiness is faked as 'ready'; a test that needs a failure sets its own.

    Buffer and Drive tests inject httpx.MockTransport and a fake gws runner, so they never get here.
    """
    from scripts.podcast_lib import drive_share

    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real gws CLI; inject a fake")
    monkeypatch.setattr(drive_share, "_gws", refuse)
    # Belt and braces: no real HTTP at all. MockTransport (used by the Buffer tests) bypasses this class.
    import httpx

    def no_network(self, request):
        raise AssertionError(f"a test tried a real network call to {request.url.host}; inject a MockTransport")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)


class GuardTripped(BaseException):
    """A test reached a real subprocess. A BaseException, so no `except Exception` in the code under test can
    turn it into an ordinary failure that is then swallowed."""


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_process: this test runs a real git, xsltproc or spawn on purpose")
    config.addinivalue_line("markers", "quote_gate: this test runs the real clip quote gate (every other test skips it)")


@pytest.fixture(autouse=True)
def clip_quote_gate_off_unless_tested(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The publish and build tests are about other rules and use fixture clips with no quote cards. Only a test marked
    quote_gate sees the real gate."""
    if request.node.get_closest_marker("quote_gate"):
        return
    from scripts.podcast_lib import clip_quote_gate

    monkeypatch.setattr(clip_quote_gate, "require", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def hermetic_secrets_and_paths(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
                               tmp_path: Path) -> None:
    """No test reads a real key, writes a real ledger or log, or starts a real process.

    - Every Buffer key name (both accounts, and the legacy one), ASANA_PAT and SIB_RELEASE_CHILD are removed from
      the environment for every test.
    - The Drive ledger, the Buffer and Asana .env paths, the Asana write log and the grants directory point into
      tmp_path, so even a leak cannot touch ~/.config or ~/.cache.
    - HOME points into tmp_path, so ~/.cache and ~/.config resolve there.
    - subprocess.run and subprocess.Popen raise GuardTripped. A test that needs a real process is marked
      @pytest.mark.real_process and keeps the real subprocess; every other test must patch its own.
    """
    import subprocess

    from scripts.podcast_lib import asana_client, buffer_client, drive_share

    from scripts.podcast_lib.secrets_env import BUFFER_KEY_NAMES

    for name in (*BUFFER_KEY_NAMES, "ASANA_PAT", "SIB_RELEASE_CHILD", "SIB_UNATTENDED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(drive_share, "LEDGER_PATH", tmp_path / "guard-cfg" / "shares.json")
    monkeypatch.setattr(buffer_client, "ENV_PATH", tmp_path / "guard.env")
    monkeypatch.setattr(asana_client, "ENV_PATH", tmp_path / "guard.env")
    monkeypatch.setattr(asana_client, "LOG_PATH", tmp_path / "guard-log" / "writes.jsonl")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if request.node.get_closest_marker("real_process"):
        return

    def refuse(*args: object, **kwargs: object) -> None:
        raise GuardTripped("a test tried to start a real process; patch subprocess in that test")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
