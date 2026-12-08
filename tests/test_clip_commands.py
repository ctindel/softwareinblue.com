"""CLI wiring for clips / linkedin / quotes / posts, run against a temp artifacts
base and a temp metadata YAML. The Drive sheet and the model are stubbed."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import clip_artifacts, config, human_gate, posting
from scripts.podcast_lib.clip_llm import LLMError
from scripts.podcast_lib.clips_sheet import ClipDef
from scripts.podcast_lib.commands import chapters as chapters_cmd
from scripts.podcast_lib.commands import clip_thumbnail as clip_thumbnail_cmd
from scripts.podcast_lib.commands import clips as clips_cmd
from scripts.podcast_lib.commands import describe as describe_cmd
from scripts.podcast_lib.commands import linkedin as linkedin_cmd
from scripts.podcast_lib.commands import posts as posts_cmd
from scripts.podcast_lib.commands import quotes as quotes_cmd

runner = CliRunner()
EP = 46


def _segment(start: float, sentence: str, speaker: str) -> dict:
    words, t = [], start
    for tok in sentence.split():
        words.append({"word": tok, "start": round(t, 2), "end": round(t + 0.4, 2), "speaker": speaker})
        t += 0.5
    return {"start": start, "end": t, "text": sentence, "speaker": speaker, "words": words}


@pytest.fixture(autouse=True)
def _at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review and promotion need a person at a terminal; tests play that person."""
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    base = tmp_path / "artifacts"
    run_dir = base / f"Episode{EP}" / "20260101-10:00:00"
    run_dir.mkdir(parents=True)
    os.chmod(base, 0o700)  # artifact roots must be owner-only
    transcript = {"language": "en", "segments": [
        _segment(302.0, "If you don't mind could you tell us about the program", "SPEAKER_01"),
        _segment(330.0, "Inside of the department of corrections for women", "SPEAKER_01"),
    ]}
    (run_dir / "transcript.json").write_text(json.dumps(transcript))
    (run_dir / "speakers.json").write_text(json.dumps({"SPEAKER_01": "Jenny White"}))

    meta_path = tmp_path / "episodes" / f"Episode{EP}" / f"SIB_E{EP}_metadata.yaml"
    meta_path.parent.mkdir(parents=True)
    meta_path.write_text(yaml.safe_dump({
        "episode": {"number": EP, "tagline": "Teaching sales reps", "tagline_highlight": "",
                    "hosts": ["Chad Tindel", "Steve Mayzak"],
                    "guest": {"slug": "jennywhite", "full_name": "Jenny White",
                              "short_title": "AE at Televerde", "linkedin": "https://www.linkedin.com/in/jenny-whitetv/"},
                    "links": {"youtube_full": "https://youtu.be/ABC123", "spotify": ""}},
        "clips": [{"number": 1, "timestamp_start": "00:05:02", "timestamp_end": "00:06:36",
                   "description": "why the model works", "overlay_text": "Overlay one",
                   "links": {"youtube": ""}}],
    }, sort_keys=False))

    monkeypatch.setattr(config, "ARTIFACTS_BASE", base)
    monkeypatch.setattr(clip_artifacts, "metadata_path", lambda n: meta_path)
    monkeypatch.setattr(posting, "metadata_path", lambda n: meta_path)
    return {"base": base, "run_dir": run_dir, "meta": meta_path}


def _sheet_clip() -> list[ClipDef]:
    return [ClipDef(number=1, start_s=302.0, end_s=396.0,
                    start_quote="If you don't mind could you tell us",
                    end_quote="Inside of the department of corrections for women for both locations",
                    description="why the model works", overlay="Overlay one")]


def _run_clips(monkeypatch: pytest.MonkeyPatch, clips=None) -> None:
    monkeypatch.setattr(clips_cmd, "fetch_clips_sheet", lambda n: clips if clips is not None else _sheet_clip())
    result = runner.invoke(app, ["clips", str(EP)])
    assert result.exit_code == 0, result.output


def _clip_dir(env: dict[str, Path], number: int = 1) -> Path:
    return env["run_dir"] / "clips" / f"clip{number}"


def _boom(*a, **k):
    raise AssertionError("model must not be called")


def _fake_draft_dict() -> dict:
    return {"linkedin": "Watch the full episode {LINK:youtube_full}",
             "linkedin-page": "Page post", "x": "Short tweet", "instagram": "IG #a",
             "facebook": "FB", "tiktok": "TT",
             "youtube_short_title": f"Episode {EP} | Clip 1 | Jenny White | AE at Televerde",
             "youtube_short_description": "Desc"}


def _fake_drafts(prompt, validate, **_):
    cleaned, errors = validate(_fake_draft_dict())
    assert errors == []
    return cleaned


QUOTES_OK = {"quotes": [
    {"quote": "If you don't mind could you tell us", "highlight": "tell us"},
    {"quote": "Inside of the department of corrections", "highlight": "department of corrections"},
    {"quote": "about the program", "highlight": "the program"},
]}


def _fake_quotes(prompt, validate, **_):
    cleaned, errors = validate(QUOTES_OK)
    assert errors == []
    return cleaned


# ---- podcast clips ---------------------------------------------------------

def test_clips_writes_artifacts_and_caches_yaml(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    data = json.loads((env["run_dir"] / "clips" / "clips.json").read_text())
    assert data["clips"][0]["number"] == 1
    assert "Jenny White:" in data["clips"][0]["text"]
    assert (_clip_dir(env) / "transcript.txt").exists()
    meta = yaml.safe_load(env["meta"].read_text())
    assert meta["clips"][0]["quote_ends_with"] == "Inside of the department of corrections for women for both locations"


def test_clips_without_transcript_fails_loud_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "empty")
    monkeypatch.setattr(clips_cmd, "fetch_clips_sheet", lambda n: _sheet_clip())
    result = runner.invoke(app, ["clips", str(EP)])
    assert result.exit_code == 2
    assert "transcribe" in result.output


def test_clips_uses_yaml_values_and_keeps_hand_edits(env, monkeypatch: pytest.MonkeyPatch) -> None:
    # The YAML overlay was typed by hand: the pipeline must use it, not the sheet's.
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"][0]["overlay_text"] = "Hand-written overlay"
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    monkeypatch.setattr(clips_cmd, "fetch_clips_sheet", lambda n: _sheet_clip())
    result = runner.invoke(app, ["clips", str(EP)])
    assert result.exit_code == 0, result.output
    assert "kept YAML" in result.output  # the disagreement with the sheet is reported
    data = json.loads((env["run_dir"] / "clips" / "clips.json").read_text())
    assert data["clips"][0]["clip"]["overlay"] == "Hand-written overlay"


def test_clips_slices_from_yaml_timestamps_not_the_sheet(env, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"][0]["timestamp_start"] = "00:05:03"  # one second later than the sheet
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    _run_clips(monkeypatch)
    data = json.loads((env["run_dir"] / "clips" / "clips.json").read_text())
    assert data["clips"][0]["clip"]["start_s"] == 303.0


def test_clips_without_yaml_uses_the_sheet_and_writes_no_yaml(env, monkeypatch: pytest.MonkeyPatch) -> None:
    env["meta"].unlink()
    monkeypatch.setattr(clips_cmd, "fetch_clips_sheet", lambda n: _sheet_clip())
    result = runner.invoke(app, ["clips", str(EP)])
    assert result.exit_code == 0, result.output
    assert "NOT cached" in result.output
    data = json.loads((env["run_dir"] / "clips" / "clips.json").read_text())
    assert data["clips"][0]["clip"]["overlay"] == "Overlay one"
    assert not env["meta"].exists()


def test_clips_rejects_a_fractional_episode_id_before_fetching(env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips_cmd, "fetch_clips_sheet", _boom)
    result = runner.invoke(app, ["clips", "Episode23.5"])
    assert result.exit_code == 2
    assert "whole number" in result.output


def test_empty_metadata_yaml_is_a_clear_error(env, monkeypatch: pytest.MonkeyPatch) -> None:
    env["meta"].write_text("")
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP), "--prompt-only"])
    assert result.exit_code == 2
    assert "not a YAML mapping" in result.output


# ---- podcast linkedin ------------------------------------------------------

def test_linkedin_prompt_only_writes_packets_without_calling_model(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP), "--prompt-only"])
    assert result.exit_code == 0, result.output
    clip_prompt = _clip_dir(env) / "prompts" / "drafts.prompt.md"
    episode_prompt = env["run_dir"] / "clips" / "episode" / "prompts" / "drafts.prompt.md"
    assert "Inside of the department" in clip_prompt.read_text()
    assert "{LINK:youtube_full}" in episode_prompt.read_text()
    # clip_youtube is empty in the YAML, so the model must not be offered it.
    assert "{LINK:clip_youtube}" not in clip_prompt.read_text()
    # The draft YouTube title is the channel format the publisher uses, never one the model invents.
    assert f"youtube_short_title (exactly: Episode {EP} | Clip 1 | Jenny White | AE at Televerde)" \
        in clip_prompt.read_text()


def test_linkedin_stores_validated_drafts_as_pending_not_published(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    monkeypatch.setattr(linkedin_cmd, "call_json", _fake_drafts)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 0, result.output
    clip = yaml.safe_load(env["meta"].read_text())["clips"][0]
    assert clip["drafts_pending"]["linkedin"] == "Watch the full episode https://youtu.be/ABC123"
    assert set(clip["drafts_pending"]) >= {"x", "instagram", "tiktok", "linkedin-page", "youtube_short_title"}
    assert "drafts" not in clip  # nothing is promoted without a human


def test_linkedin_exits_1_when_model_output_stays_invalid(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)

    def always_bad(prompt, validate, **_):
        raise LLMError("model output rejected after retry: x: 281 chars exceeds the 280 limit")

    monkeypatch.setattr(linkedin_cmd, "call_json", always_bad)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 1
    clip = yaml.safe_load(env["meta"].read_text())["clips"][0]
    assert "drafts" not in clip and "drafts_pending" not in clip


def test_linkedin_refuses_a_clip_whose_youtube_title_is_refused_and_never_lets_the_model_title_it(
        env, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-2: the publisher refuses a title over 100 characters; drafting must refuse that clip too, by name,
    rather than ask the model for a title of its own."""
    _run_clips(monkeypatch)
    meta = yaml.safe_load(env["meta"].read_text())
    meta["episode"]["guest"]["short_title"] = "t" * 90
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    for extra in ([], ["--prompt-only"]):
        result = runner.invoke(app, ["linkedin", str(EP), "1", *extra])
        assert result.exit_code == 1, result.output
        assert "clip 1" in result.output and "limit is 100" in result.output
        assert not (_clip_dir(env) / "prompts" / "drafts.prompt.md").exists()
    clip = yaml.safe_load(env["meta"].read_text())["clips"][0]
    assert "drafts" not in clip and "drafts_pending" not in clip


def test_linkedin_refuses_model_drafts_whose_youtube_title_differs_from_the_pinned_one(
        env, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-5: the stored draft title must be the channel title, so the validator the command passes refuses others."""
    _run_clips(monkeypatch)
    seen = {}

    def capture(prompt, validate, **_):
        seen["errors"] = validate({**_fake_draft_dict(), "youtube_short_title": "A model title"})[1]
        raise LLMError("model output rejected after retry")

    monkeypatch.setattr(linkedin_cmd, "call_json", capture)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 1
    assert any(e.startswith("youtube_short_title:") for e in seen["errors"])


def test_linkedin_keeps_existing_drafts_without_force(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"][0]["drafts_pending"] = {"x": "reviewed earlier"}
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 0, result.output
    assert "kept existing" in result.output
    assert yaml.safe_load(env["meta"].read_text())["clips"][0]["drafts_pending"] == {"x": "reviewed earlier"}


def test_linkedin_force_archives_the_previous_drafts_file(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    cdir = _clip_dir(env)
    (cdir / "drafts.json").write_text(json.dumps({"old": "draft"}))
    monkeypatch.setattr(linkedin_cmd, "call_json", _fake_drafts)
    result = runner.invoke(app, ["linkedin", str(EP), "1", "--force"])
    assert result.exit_code == 0, result.output
    archived = [p for p in cdir.glob("drafts.*.json")]
    assert len(archived) == 1 and json.loads(archived[0].read_text()) == {"old": "draft"}
    fresh = json.loads((cdir / "drafts.json").read_text())
    assert "slice_sha256" in fresh and "linkedin" in fresh["drafts"]


def test_linkedin_warns_when_the_slice_changed_since_drafts_were_written(env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Existing drafts are judged by the YAML; the artifact supplies the staleness warning.
    _run_clips(monkeypatch)
    cdir = _clip_dir(env)
    (cdir / "drafts.json").write_text(json.dumps({"slice_sha256": "stale", "drafts": {}}))
    meta = yaml.safe_load(env["meta"].read_text())
    next(c for c in meta["clips"] if c["number"] == 1)["drafts_pending"] = {"x": "old"}
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 0, result.output
    assert "transcript slice changed" in result.output


def test_linkedin_clip_missing_from_yaml_fails_before_any_model_call(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"] = []
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP)])
    assert result.exit_code == 2
    assert "clip 1" in result.output


def test_linkedin_empty_transcript_slice_is_a_failure_without_a_model_call(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    clips_json = env["run_dir"] / "clips" / "clips.json"
    data = json.loads(clips_json.read_text())
    data["clips"][0]["text"] = ""
    clips_json.write_text(json.dumps(data))
    monkeypatch.setattr(linkedin_cmd, "call_json", _boom)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 1
    assert "empty" in result.output


def test_linkedin_keeps_edits_made_while_the_model_was_running(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)

    def edit_during_call(prompt, validate, **_):
        # A human edits the YAML while the slow `claude -p` call is in flight.
        meta = yaml.safe_load(env["meta"].read_text())
        meta["clips"][0]["description"] = "hand edit during the model call"
        env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
        return _fake_drafts(prompt, validate)

    monkeypatch.setattr(linkedin_cmd, "call_json", edit_during_call)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 0, result.output
    final = yaml.safe_load(env["meta"].read_text())
    assert final["clips"][0]["description"] == "hand edit during the model call"
    assert "linkedin" in final["clips"][0]["drafts_pending"]


# ---- podcast quotes --------------------------------------------------------

def test_quotes_prompt_only_writes_packet(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    result = runner.invoke(app, ["quotes", str(EP), "1", "--prompt-only"])
    assert result.exit_code == 0, result.output
    prompt = (_clip_dir(env) / "prompts" / "quotes.prompt.md").read_text()
    assert "exactly 3" in prompt and "verbatim" in prompt.lower()


def test_quotes_writes_quotes_json_with_the_slice_hash(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    monkeypatch.setattr(quotes_cmd, "call_json", _fake_quotes)
    result = runner.invoke(app, ["quotes", str(EP), "1"])
    assert result.exit_code == 0, result.output
    data = json.loads((_clip_dir(env) / "quotes.json").read_text())
    assert len(data["quotes"]) == 3
    assert len(data["slice_sha256"]) == 64


def test_quotes_keeps_existing_quotes_without_force(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    (_clip_dir(env) / "quotes.json").write_text(json.dumps({"quotes": []}))
    monkeypatch.setattr(quotes_cmd, "call_json", _boom)
    result = runner.invoke(app, ["quotes", str(EP), "1"])
    assert result.exit_code == 0, result.output
    assert "kept existing" in result.output
    assert json.loads((_clip_dir(env) / "quotes.json").read_text()) == {"quotes": []}


def test_quotes_empty_transcript_fails_without_a_model_call(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_clips(monkeypatch)
    clips_json = env["run_dir"] / "clips" / "clips.json"
    data = json.loads(clips_json.read_text())
    data["clips"][0]["text"] = "  "
    clips_json.write_text(json.dumps(data))
    monkeypatch.setattr(quotes_cmd, "call_json", _boom)
    result = runner.invoke(app, ["quotes", str(EP), "1"])
    assert result.exit_code == 1
    assert "empty" in result.output
    assert not (_clip_dir(env) / "quotes.json").exists()


# ---- podcast posts ---------------------------------------------------------

def test_posts_drafts_prints_no_drafts_stored(env) -> None:
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 0, result.output
    assert "no drafts stored" in result.output


def test_posts_drafts_marks_pending_drafts_as_not_promoted(env) -> None:
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"][0]["drafts_pending"] = {"x": "a pending tweet"}
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 0, result.output
    assert "pending" in result.output and "a pending tweet" in result.output


def test_posts_promote_moves_pending_into_drafts_and_reports_it(env) -> None:
    meta = yaml.safe_load(env["meta"].read_text())
    meta["clips"][0]["drafts_pending"] = {"x": "a pending tweet"}
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["posts", str(EP), "--promote", "--clip", "1"])
    assert result.exit_code == 0, result.output
    assert "Clip 1" in result.output and "x" in result.output
    clip = yaml.safe_load(env["meta"].read_text())["clips"][0]
    assert clip["drafts"] == {"x": "a pending tweet"}
    assert "drafts_pending" not in clip


def test_posts_promote_with_nothing_pending_says_so(env) -> None:
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 0, result.output
    assert "nothing pending" in result.output


# ---- artifact run selection and episode ids --------------------------------

def test_require_run_dir_picks_the_newest_run_that_has_a_transcript(env, capsys) -> None:
    newer = env["base"] / f"Episode{EP}" / "20270101-09:00:00"
    newer.mkdir(parents=True)  # a failed or in-progress run: no transcript.json
    assert clip_artifacts.require_run_dir(EP) == env["run_dir"]
    assert "20260101-10:00:00" in capsys.readouterr().err


def test_require_run_dir_explains_when_no_run_has_a_transcript(env) -> None:
    (env["run_dir"] / "transcript.json").unlink()
    with pytest.raises(clip_artifacts.PipelineError, match="transcript.json"):
        clip_artifacts.require_run_dir(EP)


def test_artifacts_base_writable_by_others_is_refused(env) -> None:
    os.chmod(env["base"], 0o777)
    try:
        with pytest.raises(clip_artifacts.PipelineError, match="owner-only"):
            clip_artifacts.require_run_dir(EP)
    finally:
        os.chmod(env["base"], 0o700)


def test_load_slices_coerces_string_clip_numbers(env) -> None:
    env["run_dir"].joinpath("clips").mkdir()
    env["run_dir"].joinpath("clips", "clips.json").write_text(json.dumps(
        {"episode": EP, "clips": [{"number": "1", "text": "t", "sheet": {}, "clip": {}}]}))
    (only,) = clip_artifacts.load_slices(env["run_dir"])
    assert only["number"] == 1


@pytest.mark.parametrize("arg,expected", [("46", 46), ("Episode46", 46), ("/x/Episode46/", 46)])
def test_episode_number_accepts_whole_numbers_and_folders(arg: str, expected: int) -> None:
    assert clip_artifacts.episode_number(arg) == expected


@pytest.mark.parametrize("arg", ["Episode23.5", "23.5", "Episode"])
def test_episode_number_rejects_non_integer_ids_instead_of_truncating(arg: str) -> None:
    with pytest.raises(clip_artifacts.PipelineError, match="whole number"):
        clip_artifacts.episode_number(arg)


# ---- round 2: pending describe/chapters, promote gating, YAML-first writes ---

DESCRIBE_TEXT = "Three paragraphs about the episode."
CHAPTERS_OK = {"chapters": [{"timestamp": "00:00:00", "title": "Intro"},
                            {"timestamp": "00:01:40", "title": "Program"},
                            {"timestamp": "00:03:20", "title": "Corrections"}]}


def _edit_yaml(env, fn) -> None:
    meta = yaml.safe_load(env["meta"].read_text())
    fn(meta)
    env["meta"].write_text(yaml.safe_dump(meta, sort_keys=False))


def _read_yaml(env) -> dict:
    return yaml.safe_load(env["meta"].read_text())


def test_describe_writes_pending_text_and_leaves_the_live_description_alone(env, monkeypatch) -> None:
    monkeypatch.setattr(describe_cmd, "call_json", lambda prompt, validate, **_: {"youtube_description": DESCRIBE_TEXT})
    result = runner.invoke(app, ["describe", str(EP)])
    assert result.exit_code == 0, result.output
    ep = _read_yaml(env)["episode"]
    assert ep["long_description_pending"] == DESCRIBE_TEXT
    assert not ep.get("long_description")


def test_chapters_write_pending_and_leave_live_chapters_alone(env, monkeypatch) -> None:
    monkeypatch.setattr(chapters_cmd, "call_json", lambda prompt, validate, **_: validate(CHAPTERS_OK)[0])
    result = runner.invoke(app, ["chapters", str(EP)])
    assert result.exit_code == 0, result.output
    meta = _read_yaml(env)
    assert meta["chapters_pending"][0]["title"] == "Intro"
    assert "chapters" not in meta


def test_chapters_force_archives_the_previous_chapters_file(env, monkeypatch) -> None:
    monkeypatch.setattr(chapters_cmd, "call_json", lambda prompt, validate, **_: validate(CHAPTERS_OK)[0])
    assert runner.invoke(app, ["chapters", str(EP)]).exit_code == 0
    assert runner.invoke(app, ["chapters", str(EP), "--force"]).exit_code == 0
    archived = list((env["run_dir"] / "clips").glob("chapters.*.json"))
    assert len(archived) == 1


def test_promote_refuses_pending_text_nobody_reviewed(env) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="model text"))
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 1, result.output
    assert "not reviewed" in result.output
    assert not _read_yaml(env)["episode"].get("long_description")


def test_review_then_promote_prints_the_exact_text_and_promotes_it(env) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="model text"))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 0, result.output
    assert "model text" in result.output
    ep = _read_yaml(env)["episode"]
    assert ep["long_description"] == "model text"
    assert "long_description_pending" not in ep


def test_promote_refuses_text_changed_after_review_unless_yes_new(env) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="reviewed"))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="swapped after review"))
    refused = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert refused.exit_code == 1 and "not reviewed" in refused.output
    assert not _read_yaml(env)["episode"].get("long_description")
    accepted = runner.invoke(app, ["posts", str(EP), "--promote", "--yes-new"])
    assert accepted.exit_code == 0, accepted.output
    assert _read_yaml(env)["episode"]["long_description"] == "swapped after review"


def test_promote_keeps_a_hand_written_live_description_unless_replace(env) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description="hand-written",
                                                  long_description_pending="model"))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    kept = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert kept.exit_code == 1
    ep = _read_yaml(env)["episode"]
    assert ep["long_description"] == "hand-written"
    assert ep["long_description_pending"] == "model"
    replaced = runner.invoke(app, ["posts", str(EP), "--promote", "--replace"])
    assert replaced.exit_code == 0, replaced.output
    ep = _read_yaml(env)["episode"]
    assert ep["long_description"] == "model"
    previous = [v for k, v in ep.items() if k.startswith("long_description_previous_")]
    assert previous == ["hand-written"]


def test_promote_reports_a_draft_that_differs_from_a_hand_edit(env) -> None:
    _edit_yaml(env, lambda m: m["clips"][0].update(drafts={"x": "hand-edited tweet"},
                                                   drafts_pending={"x": "model tweet"}))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 1
    assert "differs" in result.output
    assert _read_yaml(env)["clips"][0]["drafts"] == {"x": "hand-edited tweet"}
    # The remaining text is a subset of what was reviewed, so it is still reviewed.
    replaced = runner.invoke(app, ["posts", str(EP), "--promote", "--replace"])
    assert replaced.exit_code == 0, replaced.output
    clip = _read_yaml(env)["clips"][0]
    assert clip["drafts"] == {"x": "model tweet"}
    previous = [v for k, v in clip.items() if k.startswith("drafts_previous_")]
    assert previous == [{"x": "hand-edited tweet"}]


def test_promote_without_clip_lists_everything_it_promotes(env) -> None:
    _edit_yaml(env, lambda m: (m["episode"].update(long_description_pending="episode text"),
                               m["clips"][0].update(drafts_pending={"x": "clip tweet"})))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 0, result.output
    assert "Full Episode" in result.output and "Clip 1" in result.output


def test_posts_drafts_shows_both_pending_kinds_and_records_the_review(env) -> None:
    _edit_yaml(env, lambda m: (m["episode"].update(long_description_pending="episode text"),
                               m.update(chapters_pending=[{"timestamp": "00:00:00", "title": "Pending intro"}])))
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 0, result.output
    assert "episode text" in result.output and "Pending intro" in result.output
    meta = _read_yaml(env)
    assert meta["episode"]["long_description_pending_reviewed_sha256"]
    assert meta["chapters_pending_reviewed_sha256"]


def test_linkedin_yaml_failure_is_reported_and_the_drafts_file_is_still_written(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    monkeypatch.setattr(linkedin_cmd, "call_json", _fake_drafts)

    def broken(path, fn):
        raise ValueError("YAML is unreadable")

    monkeypatch.setattr(linkedin_cmd, "update_metadata", broken)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 1
    assert "YAML is unreadable" in result.output
    saved = json.loads((_clip_dir(env) / "drafts.json").read_text())
    assert "linkedin" in saved["drafts"]


def test_existing_drafts_are_judged_by_the_yaml_not_by_the_artifact_file(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    (_clip_dir(env) / "drafts.json").write_text(json.dumps({"drafts": {"old": "x"}}))
    calls: list[int] = []

    def counting(prompt, validate, **_):
        calls.append(1)
        return _fake_drafts(prompt, validate)

    monkeypatch.setattr(linkedin_cmd, "call_json", counting)
    result = runner.invoke(app, ["linkedin", str(EP), "1"])
    assert result.exit_code == 0, result.output
    assert calls == [1]
    assert "kept existing" not in result.output


@pytest.mark.parametrize("bad", [True, 4.7, float("inf"), "4.0", "x"])
def test_clip_numbers_in_clips_json_must_be_integers(env, bad) -> None:
    clips = env["run_dir"] / "clips"
    clips.mkdir(exist_ok=True)
    (clips / "clips.json").write_text(json.dumps({"clips": [{"number": bad, "text": "t"}]}))
    with pytest.raises(clip_artifacts.PipelineError):
        clip_artifacts.load_slices(env["run_dir"])


def test_linkedin_prompt_uses_the_yaml_overlay_edited_after_clips_ran(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    _edit_yaml(env, lambda m: m["clips"][0].update(overlay_text="Edited overlay"))
    result = runner.invoke(app, ["linkedin", str(EP), "1", "--prompt-only"])
    assert result.exit_code == 0, result.output
    prompt = (_clip_dir(env) / "prompts" / "drafts.prompt.md").read_text()
    assert "Edited overlay" in prompt and "Overlay one" not in prompt


def test_quotes_prompt_uses_the_yaml_overlay_edited_after_clips_ran(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    _edit_yaml(env, lambda m: m["clips"][0].update(overlay_text="Edited overlay"))
    result = runner.invoke(app, ["quotes", str(EP), "1", "--prompt-only"])
    assert result.exit_code == 0, result.output
    prompt = (_clip_dir(env) / "prompts" / "quotes.prompt.md").read_text()
    assert "Edited overlay" in prompt and "Overlay one" not in prompt


def test_clip_thumbnails_keep_going_after_one_clip_fails(env, monkeypatch) -> None:
    second = ClipDef(number=2, start_s=302.0, end_s=330.0, start_quote="If you don't mind could you tell us",
                     end_quote="", description="", overlay="")
    _run_clips(monkeypatch, clips=[_sheet_clip()[0], second])
    _clip_dir(env, 1).mkdir(parents=True, exist_ok=True)
    (_clip_dir(env, 1) / "quotes.json").write_text(json.dumps(QUOTES_OK))
    _clip_dir(env, 2).mkdir(parents=True, exist_ok=True)
    (_clip_dir(env, 2) / "quotes.json").write_text(json.dumps({"oops": 1}))
    rendered: list[int] = []

    class FakeRenderer:
        def render_clip_set(self, exp, number, quotes, out_root=None):
            rendered.append(number)
            return [Path(f"/x/clip{number}/q1/d1.png")]

    monkeypatch.setattr(clip_thumbnail_cmd, "cached_exports", lambda ep, slug: object())
    monkeypatch.setattr(clip_thumbnail_cmd, "load_clip_renderer", lambda: FakeRenderer())
    # --yes-new: this test is about isolating a failing clip, not about review.
    result = runner.invoke(app, ["clip-thumbnail", str(EP), "--yes-new"])
    assert rendered == [1]  # the healthy clip still renders
    assert result.exit_code == 2, result.output  # corrupt quotes.json is a data error, not a skip
    assert "clip 2" in result.output


# ---- round 3: human gate, review timing, partial promotion, quote review ----

def _stub_renderer(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    rendered: list[int] = []

    class FakeRenderer:
        def render_clip_set(self, exp, number, quotes, out_root=None):
            rendered.append(number)
            return [Path(f"/x/clip{number}/q1/d1.png")]

    monkeypatch.setattr(clip_thumbnail_cmd, "cached_exports", lambda ep, slug: object())
    monkeypatch.setattr(clip_thumbnail_cmd, "load_clip_renderer", lambda: FakeRenderer())
    return rendered


def _pending_quotes(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    _clip_dir(env, 1).mkdir(parents=True, exist_ok=True)
    (_clip_dir(env, 1) / "quotes.json").write_text(json.dumps(QUOTES_OK))


def test_promote_refuses_without_a_terminal(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="model text"))
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 2, result.output
    assert "interactive terminal" in result.output
    assert not _read_yaml(env)["episode"].get("long_description")


def test_unattended_refuses_recording_a_review(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="model text"))
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 2, result.output
    assert "SIB_UNATTENDED" in result.output
    assert "long_description_pending_reviewed_sha256" not in _read_yaml(env)["episode"]


def test_text_changed_between_printing_and_the_locked_write_is_not_recorded(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="reviewed text"))
    real_update = posts_cmd.update_metadata

    def racing_writer(path, fn):
        # Another writer swaps the text after the reviewer read it, before the lock.
        _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="swapped in"))
        return real_update(path, fn)

    monkeypatch.setattr(posts_cmd, "update_metadata", racing_writer)
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 1, result.output
    assert "changed while reviewing" in result.output
    assert "long_description_pending_reviewed_sha256" not in _read_yaml(env)["episode"]


def test_partial_promotion_lists_what_went_live_and_what_is_still_pending(env) -> None:
    _edit_yaml(env, lambda m: m["clips"][0].update(drafts={"x": "hand-edited tweet"},
                                                   drafts_pending={"x": "model tweet", "tiktok": "tt"}))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["posts", str(EP), "--promote"])
    assert result.exit_code == 1, result.output
    assert "Promoted: Clip 1: drafts: tiktok" in result.output
    assert "Still pending: Clip 1: drafts: x" in result.output


def test_drafts_with_nothing_pending_leaves_the_yaml_alone(env) -> None:
    before = env["meta"].read_bytes()
    result = runner.invoke(app, ["posts", str(EP), "--drafts"])
    assert result.exit_code == 0, result.output
    assert env["meta"].read_bytes() == before
    assert "recorded review" not in result.output


def test_clip_number_with_surrounding_spaces_matches_the_clip_filter(env) -> None:
    _edit_yaml(env, lambda m: m["clips"][0].update(number=" 1 ", drafts_pending={"x": "spaced tweet"}))
    result = runner.invoke(app, ["posts", str(EP), "--drafts", "--clip", "1"])
    assert result.exit_code == 0, result.output
    assert "spaced tweet" in result.output


def test_clip_thumbnail_refuses_quotes_nobody_reviewed(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["clip-thumbnail", str(EP)])
    assert result.exit_code == 1, result.output
    assert "not reviewed" in result.output
    assert rendered == []


def test_reviewed_quotes_render_after_posts_drafts_records_the_review(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    result = runner.invoke(app, ["clip-thumbnail", str(EP)])
    assert result.exit_code == 0, result.output
    assert rendered == [1]


def test_quotes_changed_after_review_are_refused_again(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    edited = dict(QUOTES_OK, quotes=[dict(QUOTES_OK["quotes"][0], quote="Edited after review")]
                  + QUOTES_OK["quotes"][1:])
    (_clip_dir(env, 1) / "quotes.json").write_text(json.dumps(edited))
    result = runner.invoke(app, ["clip-thumbnail", str(EP)])
    assert result.exit_code == 1 and "not reviewed" in result.output
    assert rendered == []


def test_yes_new_renders_unreviewed_quotes(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["clip-thumbnail", str(EP), "--yes-new"])
    assert result.exit_code == 0, result.output
    assert rendered == [1]


def test_describe_refuses_to_replace_pending_text_without_force(env, monkeypatch) -> None:
    from scripts.podcast_lib.commands import describe as describe_mod

    monkeypatch.setattr(describe_mod, "call_json", lambda prompt, validate, **_: {"youtube_description": "first"})
    assert runner.invoke(app, ["describe", str(EP)]).exit_code == 0
    monkeypatch.setattr(describe_mod, "call_json", _boom)
    refused = runner.invoke(app, ["describe", str(EP)])
    assert refused.exit_code == 3 and "pass --force" in refused.output
    assert _read_yaml(env)["episode"]["long_description_pending"] == "first"


def test_describe_force_archives_the_previous_artifact_and_replaces_the_pending_text(env, monkeypatch) -> None:
    from scripts.podcast_lib.commands import describe as describe_mod

    monkeypatch.setattr(describe_mod, "call_json", lambda prompt, validate, **_: {"youtube_description": "first"})
    assert runner.invoke(app, ["describe", str(EP)]).exit_code == 0
    monkeypatch.setattr(describe_mod, "call_json", lambda prompt, validate, **_: {"youtube_description": "second"})
    result = runner.invoke(app, ["describe", str(EP), "--force"])
    assert result.exit_code == 0, result.output
    assert _read_yaml(env)["episode"]["long_description_pending"] == "second"
    assert len(list((env["run_dir"] / "clips").glob("description.*.json"))) == 1


# ---- round 4: exit codes, --show, gate on --yes-new, race on promote, quotes shape ----

class _FakeExp:
    QUOTE_TAGLINE = "Teaching sales reps"
    RENDER_TARGETS: list = []
    OUT_DIR = Path("/x")

    def render_one(self, *a) -> None:
        pass

    def make_profile_pics(self, variant) -> None:
        pass


def _stub_main_thumbnails(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.podcast_lib.commands import thumbnail as thumbnail_cmd
    monkeypatch.setattr(thumbnail_cmd, "cached_exports", lambda ep, slug: _FakeExp())


def test_thumbnail_exits_0_when_clip_artifacts_are_absent(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 0, result.output
    assert "clip cards skipped" in result.output
    assert rendered == []


def test_thumbnail_skips_a_clip_whose_quotes_were_never_generated(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _run_clips(monkeypatch)  # clip artifacts exist, but `podcast quotes` has not run
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 0, result.output
    assert "clip cards skipped: clip 1 has no quotes.json" in result.output
    assert rendered == []


def test_thumbnail_exits_1_only_when_quotes_exist_but_are_unreviewed(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 1, result.output
    assert "not reviewed" in result.output
    assert rendered == []


def test_thumbnail_main_only_leaves_the_clip_cards_alone(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["thumbnail", str(EP), "--main-only"])
    assert result.exit_code == 0, result.output
    assert rendered == []


def test_yes_new_needs_a_person_at_a_terminal_on_clip_thumbnail(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    result = runner.invoke(app, ["clip-thumbnail", str(EP), "--yes-new"])
    assert result.exit_code == 2, result.output
    assert "rendering unreviewed quotes" in result.output
    assert rendered == []


def test_yes_new_needs_a_person_at_a_terminal_on_thumbnail(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    result = runner.invoke(app, ["thumbnail", str(EP), "--yes-new"])
    assert result.exit_code == 2, result.output
    assert "rendering unreviewed quotes" in result.output
    assert rendered == []


def test_chapters_already_pending_exits_3(env, monkeypatch) -> None:
    monkeypatch.setattr(chapters_cmd, "call_json", lambda prompt, validate, **_: validate(CHAPTERS_OK)[0])
    assert runner.invoke(app, ["chapters", str(EP)]).exit_code == 0
    result = runner.invoke(app, ["chapters", str(EP)])
    assert result.exit_code == 3, result.output
    assert "already pending" in result.output


def test_describe_already_pending_exits_3(env, monkeypatch) -> None:
    monkeypatch.setattr(describe_cmd, "call_json", lambda prompt, validate, **_: {"youtube_description": DESCRIBE_TEXT})
    assert runner.invoke(app, ["describe", str(EP)]).exit_code == 0
    result = runner.invoke(app, ["describe", str(EP)])
    assert result.exit_code == 3, result.output
    assert "already pending" in result.output


def test_chapters_are_not_refused_because_live_chapters_exist(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m.update(chapters=[{"timestamp": "00:00:00", "title": "Live"}]))
    monkeypatch.setattr(chapters_cmd, "call_json", lambda prompt, validate, **_: validate(CHAPTERS_OK)[0])
    result = runner.invoke(app, ["chapters", str(EP)])
    assert result.exit_code == 0, result.output
    meta = _read_yaml(env)
    assert meta["chapters_pending"][0]["title"] == "Intro"
    assert meta["chapters"] == [{"timestamp": "00:00:00", "title": "Live"}]


def test_chapters_help_describes_pending_text_not_live_chapters() -> None:
    result = runner.invoke(app, ["chapters", "--help"])
    text = " ".join(result.output.split())
    assert "already pending review" in text
    assert "Replace live chapters" not in text


def test_quotes_json_has_no_status_field(env, monkeypatch) -> None:
    _run_clips(monkeypatch)
    monkeypatch.setattr(quotes_cmd, "call_json", _fake_quotes)
    result = runner.invoke(app, ["quotes", str(EP), "1"])
    assert result.exit_code == 0, result.output
    data = json.loads((_clip_dir(env) / "quotes.json").read_text())
    assert "status" not in data
    assert data["quotes"][0]["source"].startswith("Jenny White: If you")


def test_show_is_read_only_needs_no_terminal_and_exits_0_with_pending_items(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="model text"))
    before = env["meta"].read_bytes()
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    result = runner.invoke(app, ["posts", str(EP), "--drafts", "--show"])
    assert result.exit_code == 0, result.output
    assert "model text" in result.output
    assert env["meta"].read_bytes() == before


def test_show_displays_quote_source_spans(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    # quotes.json as `podcast quotes` writes it: each quote carries its transcript span.
    with_source = {"quotes": [dict(q, source=q["quote"]) for q in QUOTES_OK["quotes"]]}
    (_clip_dir(env, 1) / "quotes.json").write_text(json.dumps(with_source))
    result = runner.invoke(app, ["posts", str(EP), "--drafts", "--show"])
    assert result.exit_code == 0, result.output
    assert "source:" in result.output
    assert "If you don't mind could you tell us" in result.output


def test_corrupt_quotes_json_is_reported_not_a_traceback(env, monkeypatch) -> None:
    _pending_quotes(env, monkeypatch)
    (_clip_dir(env, 1) / "quotes.json").write_text("{not json")
    result = runner.invoke(app, ["posts", str(EP), "--drafts", "--show"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    assert "quotes.json is unreadable" in result.output


def test_unsafe_base_is_warned_about_in_posts_not_swallowed(env) -> None:
    env["base"].chmod(0o755)
    result = runner.invoke(app, ["posts", str(EP), "--drafts", "--show"])
    assert "chmod 700" in result.output, result.output


def test_promote_refuses_when_pending_text_changes_before_the_locked_write(env, monkeypatch) -> None:
    _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="reviewed text"))
    assert runner.invoke(app, ["posts", str(EP), "--drafts"]).exit_code == 0
    real_update = posts_cmd.update_metadata

    def racing_writer(path, fn):
        # Another writer swaps the text between the print and the locked promotion.
        _edit_yaml(env, lambda m: m["episode"].update(long_description_pending="swapped in"))
        return real_update(path, fn)

    monkeypatch.setattr(posts_cmd, "update_metadata", racing_writer)
    result = runner.invoke(app, ["posts", str(EP), "--promote", "--yes-new"])
    assert result.exit_code == 1, result.output
    assert "pending text changed" in result.output
    meta = _read_yaml(env)["episode"]
    assert not meta.get("long_description")
    assert meta["long_description_pending"] == "swapped in"


# ---- round 5: thumbnail exit codes, posts --show needs --drafts ----

def test_thumbnail_with_an_unsafe_base_exits_2_with_a_message_not_a_traceback(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    env["base"].chmod(0o755)
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 2, result.output
    assert "chmod 700" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert rendered == []


def test_thumbnail_with_a_corrupt_clips_json_exits_2_with_a_message(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _run_clips(monkeypatch)
    (env["run_dir"] / "clips" / "clips.json").write_text("{not json")
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 2, result.output
    assert "clips.json" in result.output and "not valid JSON" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)


def test_thumbnail_with_a_corrupt_quotes_json_exits_2_with_a_message(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    (_clip_dir(env, 1) / "quotes.json").write_text("{not json")
    rendered = _stub_renderer(monkeypatch)
    result = runner.invoke(app, ["thumbnail", str(EP)])
    assert result.exit_code == 2, result.output
    assert "quotes.json is unreadable" in result.output
    assert rendered == []


def test_main_only_with_yes_new_never_needs_a_terminal(env, monkeypatch) -> None:
    _stub_main_thumbnails(monkeypatch)
    _pending_quotes(env, monkeypatch)
    rendered = _stub_renderer(monkeypatch)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    result = runner.invoke(app, ["thumbnail", str(EP), "--main-only", "--yes-new"])
    assert result.exit_code == 0, result.output
    assert rendered == []


def test_show_without_drafts_is_a_clear_error(env) -> None:
    result = runner.invoke(app, ["posts", str(EP), "--show"])
    assert result.exit_code == 2, result.output
    assert "--show needs --drafts" in result.output

