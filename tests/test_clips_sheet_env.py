"""The clips-sheet gws call gets a minimal environment, not a copy of the whole process environment (SEC-L1).

Why: a child that inherits BUFFER_API_KEY or any other credential is a credential leak for no reason."""
from __future__ import annotations

from scripts.podcast_lib import clips_sheet


def test_the_gws_call_for_the_clips_sheet_carries_no_credentials(monkeypatch):
    seen: dict = {}

    class Proc:
        returncode = 0
        stdout = "{}"
        stderr = ""

    def run(argv, **kw):
        seen["env"] = kw["env"]
        return Proc()
    monkeypatch.setattr(clips_sheet.subprocess, "run", run)
    monkeypatch.setenv("BUFFER_API_KEY", "bfr-secret-value")
    monkeypatch.setenv("ASANA_PAT", "asana-secret-value")
    clips_sheet._gws_json(["sheets", "spreadsheets", "list"])
    env = seen["env"]
    assert "BUFFER_API_KEY" not in env and "ASANA_PAT" not in env
    assert env["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"] == str(clips_sheet.GWS_CONFIG_DIR)
