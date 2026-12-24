"""The speaker timeline decides whose name the burned-in tab must show, so it must never guess.

Why these rules (owner): the tab always shows FIRST AND LAST name; the per-person StreamYard source file names say who
is who; and tooling must never be unsure who is speaking, so an unknown speaker or an unknown full name is an error,
not a default. A person counts as speaking only when their own track is the loudest and at least 6 dB above every
other track for 0.8 s, because every mic hears the others a little (bleed) and a cough is not a turn.
"""
from __future__ import annotations

import math
import shutil
import struct
import wave
from pathlib import Path

import pytest

from scripts.podcast_lib import speaker_map as sm

HOP = 0.1
QUIET = -80.0
META = {"episode": {"hosts": ["Chad Tindel", "Steve Mayzak"],
                    "guest": {"full_name": "Dr. Roberta Lenger Kang", "tab_name": "Roberta Kang"}}}


META_HOSTS = {"episode": {"hosts": ["Chad Tindel", "Steve Mayzak"]}}
META_CHAD = {"episode": {"hosts": ["Chad Tindel"]}}


def _levels(spec: dict[str, list[tuple[float, float, float]]], total: float) -> dict[str, list[float]]:
    """spec: person -> [(start, end, dB)]; everything else is QUIET."""
    n = round(total / HOP)
    out = {p: [QUIET] * n for p in spec}
    for p, spans in spec.items():
        for a, b, db in spans:
            for i in range(round(a / HOP), min(n, round(b / HOP))):
                out[p][i] = db
    return out


def test_alternating_speakers_become_segments() -> None:
    lv = _levels({"chad": [(0, 4, -20)], "steve": [(4, 8, -20)]}, 8)
    tl = sm.activity_timeline(lv, HOP)
    assert [(s["speaker"], round(s["start"], 1), round(s["end"], 1)) for s in tl] == [
        ("chad", 0.0, 4.0), ("steve", 4.0, 8.0)]


def test_bleed_under_six_db_never_attributes_a_speaker() -> None:
    # Steve's mic hears Chad only 3 dB lower: that is crosstalk, not a clear turn for either of them.
    lv = _levels({"chad": [(0, 4, -20)], "steve": [(0, 4, -23)]}, 4)
    assert sm.activity_timeline(lv, HOP) == []


def test_bleed_ten_db_down_still_attributes_the_loud_speaker() -> None:
    lv = _levels({"chad": [(0, 4, -20)], "steve": [(0, 4, -30)]}, 4)
    assert [s["speaker"] for s in sm.activity_timeline(lv, HOP)] == ["chad"]


def test_a_blip_shorter_than_08s_is_not_a_turn() -> None:
    lv = _levels({"chad": [(0, 6, -20)], "steve": [(2, 2.5, -10)]}, 6)
    # Steve's 0.5 s cough/"mm-hm" neither becomes a segment nor splits Chad's.
    assert [(s["speaker"]) for s in sm.activity_timeline(lv, HOP)] == ["chad"]


def test_silence_is_nobody_not_the_last_speaker() -> None:
    lv = _levels({"chad": [(0, 2, -20)], "steve": [(5, 8, -20)]}, 8)
    tl = sm.activity_timeline(lv, HOP)
    assert [s["speaker"] for s in tl] == ["chad", "steve"]
    assert tl[0]["end"] <= 2.1 and tl[1]["start"] >= 4.9


def test_names_expand_hosts_and_guest_to_full_names() -> None:
    names = sm.resolve_full_names(["chad", "steve", "roberta"], META)
    assert names == {"chad": "Chad Tindel", "steve": "Steve Mayzak", "roberta": "Dr. Roberta Lenger Kang"}


def test_unknown_first_name_is_an_error_not_a_guess() -> None:
    with pytest.raises(sm.SpeakerError, match="zed"):
        sm.resolve_full_names(["chad", "zed"], META)


def test_guest_without_a_full_name_is_an_error() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel", "Steve Mayzak"], "guest": {"full_name": ""}}}
    with pytest.raises(sm.SpeakerError, match="roberta"):
        sm.resolve_full_names(["roberta"], meta)


def test_a_one_word_full_name_is_refused_because_the_tab_needs_first_and_last() -> None:
    meta = {"episode": {"hosts": [], "guest": {"full_name": "Roberta"}}}
    with pytest.raises(sm.SpeakerError, match="first and last"):
        sm.resolve_full_names(["roberta"], meta)


def test_tab_name_is_first_and_last_without_title_or_middle_names() -> None:
    assert sm.tab_name("Chad Tindel") == "Chad Tindel"
    assert sm.tab_name("Dr. Roberta Kang") == "Roberta Kang"
    assert sm.tab_name("Dr. Roberta Lenger Kang", "Roberta Kang") == "Roberta Kang"


def test_speech_nobody_can_be_attributed_to_is_an_error() -> None:
    # Both mics hot and equal for 3 s: we do not know who is talking, and the tab must not be left to chance.
    lv = _levels({"chad": [(0, 3, -20)], "steve": [(0, 3, -20)]}, 3)
    with pytest.raises(sm.SpeakerError, match="who is speaking"):
        sm.speaker_timeline_from_levels(lv, HOP, META_HOSTS)


def test_short_crosstalk_is_tolerated_but_long_crosstalk_is_not() -> None:
    lv = _levels({"chad": [(0, 2, -20), (2, 3, -20), (3, 6, -20)], "steve": [(2, 3, -21)]}, 6)
    tl = sm.speaker_timeline_from_levels(lv, HOP, META_HOSTS)
    assert {s["speaker"] for s in tl} == {"Chad Tindel"}


def test_timeline_carries_full_names() -> None:
    lv = _levels({"chad": [(0, 4, -20)], "steve": [(4, 8, -20)]}, 8)
    tl = sm.speaker_timeline_from_levels(lv, HOP, META_HOSTS)
    assert [s["speaker"] for s in tl] == ["Chad Tindel", "Steve Mayzak"]


def _wav(path: Path, spans: list[tuple[float, float, float]], total: float) -> None:
    rate = 16000
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(total * rate)):
            t = i / rate
            amp = 0.0
            for a, b, db in spans:
                if a <= t < b:
                    amp = 10 ** (db / 20)
            frames += struct.pack("<h", int(32767 * amp * math.sin(2 * math.pi * 220 * t)))
        w.writeframes(bytes(frames))


@pytest.mark.real_process
@pytest.mark.skipif(shutil.which("ffmpeg") is None,
                    reason="ffmpeg is not installed: the audio decoding tests were NOT run")
def test_timeline_from_real_per_person_audio_files(tmp_path: Path) -> None:
    _wav(tmp_path / "SIB_E99_sy_local_chad_audio.wav", [(0, 3, -12)], 6)
    _wav(tmp_path / "SIB_E99_sy_local_steve_audio.wav", [(3, 6, -12)], 6)
    tl = sm.speaker_timeline({"chad": tmp_path / "SIB_E99_sy_local_chad_audio.wav",
                              "steve": tmp_path / "SIB_E99_sy_local_steve_audio.wav"}, META_HOSTS, hop_s=HOP)
    assert [s["speaker"] for s in tl] == ["Chad Tindel", "Steve Mayzak"]
    assert abs(tl[0]["end"] - 3.0) < 0.3 and abs(tl[1]["start"] - 3.0) < 0.3


@pytest.mark.real_process
@pytest.mark.skipif(shutil.which("ffmpeg") is None,
                    reason="ffmpeg is not installed: the audio decoding tests were NOT run")
def test_unreadable_audio_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "bad.wav").write_bytes(b"not audio")
    with pytest.raises(sm.SpeakerError, match="bad.wav"):
        sm.speaker_timeline({"chad": tmp_path / "bad.wav"}, META_CHAD, hop_s=HOP)


# ---- review round 1 (S2, S5, S6) ----------------------------------------------------------------------------

def test_s2_a_person_named_in_the_metadata_without_a_track_is_an_error() -> None:
    # Why: the missing guest's voice bleeds into the other mics and would be credited to a host, so the tab would
    # show the wrong name with full confidence.
    lv = _levels({"chad": [(0, 4, -20)], "steve": [(4, 8, -20)]}, 8)
    with pytest.raises(sm.SpeakerError, match="Roberta"):
        sm.speaker_timeline_from_levels(lv, HOP, META)


def test_s2_missing_track_fails_before_any_audio_is_decoded() -> None:
    def boom(*a, **k):
        raise AssertionError("audio must not be decoded when a track is missing")
    with pytest.raises(sm.SpeakerError, match="Roberta"):
        sm.speaker_timeline({"chad": Path("c.wav"), "steve": Path("s.wav")}, META, run=boom)


def test_s5_two_people_with_the_same_first_name_are_ambiguous() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel", "Chad Smith"]}}
    with pytest.raises(sm.SpeakerError, match="ambiguous"):
        sm.resolve_full_names(["chad"], meta)


def test_s6_surname_particles_and_suffixes_are_kept() -> None:
    assert sm.tab_name("Maria de la Cruz") == "Maria de la Cruz"
    assert sm.tab_name("Chad Tindel Jr.") == "Chad Tindel Jr."
    assert sm.tab_name("Prof. Maria E. de la Cruz Jr.") == "Maria de la Cruz Jr."
    assert sm.tab_name("Mrs. Jane Q. Doe") == "Jane Doe"
    assert sm.tab_name("Ms. Ann Lee") == "Ann Lee"


def test_s6_explicit_tab_name_in_the_metadata_overrides_the_rule() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel", "Steve Mayzak"],
                        "guest": {"full_name": "Dr. Roberta Lenger Kang", "tab_name": "Bert Kang"},
                        "tab_names": {"Steve Mayzak": "Steve M. Mayzak"}}}
    assert sm.tab_names(meta) == {"Chad Tindel": "Chad Tindel", "Steve Mayzak": "Steve M. Mayzak",
                                  "Dr. Roberta Lenger Kang": "Bert Kang"}
    lv = _levels({"chad": [(0, 3, -20)], "steve": [(3, 6, -20)], "roberta": [(6, 9, -20)]}, 9)
    tl = sm.speaker_timeline_from_levels(lv, HOP, meta)
    assert [s["tab"] for s in tl] == ["Chad Tindel", "Steve M. Mayzak", "Bert Kang"]


def test_s6_a_one_word_override_is_refused_because_the_tab_needs_first_and_last() -> None:
    meta = {"episode": {"hosts": [], "guest": {"full_name": "Roberta Kang", "tab_name": "Roberta"}}}
    with pytest.raises(sm.SpeakerError, match="first and last"):
        sm.tab_names(meta)


# ---- review round 2 (N4, N6) -----------------------------------------------------------------------------------

def test_n4_a_compound_given_name_without_an_override_is_refused() -> None:
    # Why: "La Toya Jackson" would become "La Jackson", a wrong name on air; tooling must not guess.
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name("La Toya Jackson")
    assert sm.tab_name("La Toya Jackson", "La Toya Jackson") == "La Toya Jackson"


def test_n4_four_real_name_tokens_are_refused_without_an_override() -> None:
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name("Mary Jane Watson Parker")
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name("Dr. Mary Jane Watson Parker")
    assert sm.tab_name("Mary Jane Watson Parker", "Mary Parker") == "Mary Parker"


def test_n4_a_single_middle_name_is_no_longer_dropped_without_an_override() -> None:
    # Superseded by round 3 (M3): "Roberta Lenger Kang" and "Jo Ann Smith" look the same to code, so neither is guessed.
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name("Maria Elena de la Cruz")


def test_n4_a_particle_as_the_middle_token_is_never_dropped() -> None:
    assert sm.tab_name("Maria de Cruz") == "Maria de Cruz"


def test_n6_two_people_with_the_same_tab_name_are_refused() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel", "Steve Mayzak"], "tab_names": {"Steve Mayzak": "chad  TINDEL"}}}
    with pytest.raises(sm.SpeakerError, match="same tab"):
        sm.tab_names(meta)


def test_n6_a_guest_override_equal_to_a_host_tab_is_refused() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel"], "guest": {"full_name": "Pat Doe", "tab_name": "Chad Tindel"}}}
    with pytest.raises(sm.SpeakerError, match="same tab"):
        sm.tab_names(meta)


def test_nit_a_non_string_tab_name_gets_a_clear_error() -> None:
    meta = {"episode": {"hosts": ["Chad Tindel"], "tab_names": {"Chad Tindel": 5}}}
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_names(meta)


# ---- review round 3 (M2, M3): credentials, plausible surname, middle names ------------------------------------------

@pytest.mark.parametrize("full, tab", [
    ("Roberta Kang M.D.", "Roberta Kang"), ("Roberta Kang MD", "Roberta Kang"), ("Roberta Kang MBA", "Roberta Kang"),
    ("Roberta Kang, PhD", "Roberta Kang"), ("Roberta Kang Ph.D.", "Roberta Kang"), ("Dr. Roberta Kang CPA", "Roberta Kang"),
    ("Pat Doe Esq.", "Pat Doe"), ("Roberta Kang, MBA, CPA", "Roberta Kang"),
    ("Chad Tindel Jr.", "Chad Tindel Jr."), ("Chad Tindel Sr", "Chad Tindel Sr"), ("Chad Tindel II", "Chad Tindel II"),
    ("Chad Tindel III", "Chad Tindel III"), ("Chad Tindel IV", "Chad Tindel IV"),
    ("Chad Tindel Jr., PhD", "Chad Tindel Jr."),
])
def test_m2_credentials_are_dropped_and_generational_suffixes_kept(full: str, tab: str) -> None:
    # Why: owner rule is first and last name; "Roberta M.D." or "Roberta MBA" on air is a wrong name.
    assert sm.tab_name(full) == tab


@pytest.mark.parametrize("full", ["Roberta K4ng", "Roberta XYZ", "Roberta K.ang", "Roberta KANG", "Roberta Kang7"])
def test_m2_an_implausible_surname_is_refused(full: str) -> None:
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name(full)


@pytest.mark.parametrize("full", ["Jo Ann Smith", "Dr. Roberta Lenger Kang", "Roberta Lenger Kang Jr.",
                                  "Maria Elena de la Cruz", "La Toya Jackson"])
def test_m3_a_middle_token_that_is_not_a_particle_needs_an_override(full: str) -> None:
    # Why: "Jo Ann Smith" silently became "Jo Smith"; tooling must not guess which token is the middle name.
    with pytest.raises(sm.SpeakerError, match="tab_name"):
        sm.tab_name(full)


def test_m3_an_override_resolves_the_ambiguous_name_and_particles_and_initials_still_work() -> None:
    assert sm.tab_name("Jo Ann Smith", "Jo Ann Smith") == "Jo Ann Smith"
    assert sm.tab_name("La Toya Jackson", "La Toya Jackson") == "La Toya Jackson"
    assert sm.tab_name("Maria de la Cruz") == "Maria de la Cruz"
    assert sm.tab_name("Mrs. Jane Q. Doe") == "Jane Doe"


# E45 clips burned "Roberta Lenger" (first + middle name) for Dr. Roberta Lenger Kang. Middle names are never guessed
# (see the n4 tests above), so a guest with one needs an explicit `guest.tab_name` in the episode metadata. This reads
# the real metadata files: a committed episode must never be left in a state where its tab cannot be resolved.
EPISODES = Path(__file__).resolve().parent.parent / "episodes"


def _real_meta(number: int) -> dict:
    import yaml
    return yaml.safe_load((EPISODES / f"Episode{number}" / f"SIB_E{number}_metadata.yaml").read_text())


def test_e45_metadata_gives_the_guest_the_tab_roberta_kang_not_roberta_lenger() -> None:
    tabs = sm.tab_names(_real_meta(45))
    assert tabs["Dr. Roberta Lenger Kang"] == "Roberta Kang"
    assert "Lenger" not in " ".join(tabs.values())


def test_every_committed_episode_with_a_guest_resolves_its_tabs() -> None:
    """A guest whose full name needs a decision (middle name) must carry the decision in the metadata."""
    import yaml
    for path in sorted(EPISODES.glob("Episode*/SIB_E*_metadata.yaml")):
        meta = yaml.safe_load(path.read_text())
        guest = ((meta or {}).get("episode") or {}).get("guest") or {}
        if (guest.get("full_name") or "").strip():
            sm.tab_names(meta)   # raises SpeakerError naming the person if the tab cannot be decided
