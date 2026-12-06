"""populate_show_notes must not write a whole-file copy that was read before
its network call; a hand edit made during the call has to survive."""
from __future__ import annotations

from pathlib import Path

import yaml

from scripts.podcast_lib import fetch_show_notes as fsn

DESCRIPTION = "Intro paragraph.\n\nShow Notes and Links Mentioned:\n\nTools: https://example.com/tools"


def test_show_notes_write_keeps_a_hand_edit_made_during_the_network_call(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(yaml.safe_dump({"episode": {"number": 46, "tagline": "old"}, "clips": []}))
    monkeypatch.setattr(fsn, "yaml_metadata_path", lambda n: path)
    monkeypatch.setattr(fsn, "_hugo_youtube_id", lambda n: "abc123")

    def slow_fetch(youtube_id: str) -> str:
        meta = yaml.safe_load(path.read_text())
        meta["episode"]["tagline"] = "hand edit during the fetch"
        path.write_text(yaml.safe_dump(meta))
        return DESCRIPTION

    monkeypatch.setattr(fsn, "fetch_youtube_description", slow_fetch)
    result = fsn.populate_show_notes(46)
    assert result["action"] == "wrote"
    final = yaml.safe_load(path.read_text())
    assert final["episode"]["tagline"] == "hand edit during the fetch"
    assert final["episode"]["show_notes"][0]["heading"] == "Tools"


def test_show_notes_set_by_someone_else_during_the_fetch_are_not_overwritten(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(yaml.safe_dump({"episode": {"number": 46}, "clips": []}))
    monkeypatch.setattr(fsn, "yaml_metadata_path", lambda n: path)
    monkeypatch.setattr(fsn, "_hugo_youtube_id", lambda n: "abc123")

    def fetch_and_race(youtube_id: str) -> str:
        meta = yaml.safe_load(path.read_text())
        meta["episode"]["show_notes"] = [{"heading": "Hand written", "items": []}]
        path.write_text(yaml.safe_dump(meta))
        return DESCRIPTION

    monkeypatch.setattr(fsn, "fetch_youtube_description", fetch_and_race)
    result = fsn.populate_show_notes(46)
    assert result["action"] == "skip"
    final = yaml.safe_load(path.read_text())
    assert final["episode"]["show_notes"][0]["heading"] == "Hand written"


def test_an_empty_metadata_file_is_a_clean_failure_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text("")
    monkeypatch.setattr(fsn, "yaml_metadata_path", lambda n: path)
    result = fsn.populate_show_notes(46)
    assert result["action"] == "fail"
    assert "not a YAML mapping" in result["reason"]
