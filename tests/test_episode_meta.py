"""Episode metadata loader for the thumbnail design scripts.

Why these tests exist: gen_sib_exports read tagline and tagline_highlight with regexes that
matched only double-quoted values, while the pipeline writes the YAML through PyYAML, which
emits plain scalars. Every episode whose tagline was not double-quoted rendered the literal
text "(missing tagline)" with no highlight. These tests pin the values to what the YAML
means, and make a missing tagline a hard failure instead of a silent placeholder.
"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib.episode_meta import EpisodeMetaError, load_episode_meta

REPO = Path(__file__).resolve().parent.parent
EPISODES = REPO / "episodes"
TRACKED = sorted(EPISODES.glob("Episode*/SIB_E*_metadata.yaml"))

# The pre-fix parser, kept here as the oracle for values it could read (double-quoted ones).
LEGACY_TAGLINE = re.compile(r'^\s+tagline:\s*"([^"]+)"', re.MULTILINE)
LEGACY_HIGHLIGHT = re.compile(r'^\s+tagline_highlight:\s*"([^"]*)"', re.MULTILINE)
LEGACY_MATCHED = [p for p in TRACKED if LEGACY_TAGLINE.search(p.read_text(encoding="utf-8"))]

E46_TEXT = """\
schema_version: 1
episode:
  number: 46
  posting_date: '2026-12-08'
  tagline: I went for the money, and found a career
  tagline_highlight: found a career
  guest:
    slug: jennywhite
    full_name: Jenny White
    full_title: Strategic Account Director on the field sales team at Televerde
    short_title: Strategic Account Director at Televerde
    company: Televerde
"""


def _write(tmp_path: Path, episode_body: str, *, number: str = "46") -> Path:
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(f"schema_version: 1\nepisode:\n  number: {number}\n{episode_body}", encoding="utf-8")
    return path


def _expected_number(folder_name: str) -> str:
    n = folder_name.removeprefix("Episode")
    return str(int(n)) if n.isdigit() else n


def test_e46_plain_scalars_render_the_real_tagline(tmp_path: Path) -> None:
    # Before the fix this rendered 'tagline="(missing tagline)" highlights=[]' for the exact E46 file.
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(E46_TEXT, encoding="utf-8")
    meta = load_episode_meta(path, expected_number="46")
    assert meta.tagline == "I went for the money, and found a career"
    assert meta.highlights == ("found a career",)
    assert meta.number == "46"
    assert meta.guest is not None
    assert meta.guest.full_name == "Jenny White"
    assert meta.guest.short_title == "Strategic Account Director at Televerde"
    assert meta.guest.company == "Televerde"


def test_tracked_e46_file_renders_the_real_tagline() -> None:
    meta = load_episode_meta(EPISODES / "Episode46" / "SIB_E46_metadata.yaml", expected_number="46")
    assert meta.tagline == "I went for the money, and found a career"
    assert meta.highlights == ("found a career",)


@pytest.mark.parametrize(
    "episode_body, expected",
    [
        ("  tagline: Content is king\n", "Content is king"),
        ("  tagline: 'Sell like a human'\n", "Sell like a human"),
        ('  tagline: "Sell like a human"\n', "Sell like a human"),
        ("  tagline: Plain text  # a trailing note\n", "Plain text"),
        ('  tagline: "Ship #1 now"\n', "Ship #1 now"),
        ("  tagline: Price is 3:1 at best\n", "Price is 3:1 at best"),
        ('  tagline: "Price: quality first"\n', "Price: quality first"),
        ("  tagline: Café culture — naïve ✓\n", "Café culture — naïve ✓"),
        ("  tagline: We don't 'do' quotes\n", "We don't 'do' quotes"),
        ("  tagline: >\n    Folded across\n    two lines\n", "Folded across two lines"),
        ("  tagline: |\n    Literal\n    block\n", "Literal block"),
    ],
    ids=["plain", "single-quoted", "double-quoted", "comment", "hash-in-quotes", "colon-no-space",
         "colon-quoted", "non-ascii", "embedded-quotes", "folded", "literal-block"],
)
def test_every_yaml_scalar_form_yields_the_same_text(tmp_path: Path, episode_body: str, expected: str) -> None:
    # Why: the render uses this text verbatim, so each YAML spelling of one tagline must produce it.
    meta = load_episode_meta(_write(tmp_path, episode_body))
    assert meta.tagline == expected


@pytest.mark.parametrize("tagline_line", ["  tagline:\n", "  tagline: ''\n", "  tagline: '   '\n", ""],
                         ids=["null", "empty-single", "blank", "absent"])
def test_missing_or_empty_tagline_fails_loudly(tmp_path: Path, tagline_line: str) -> None:
    # Why: a placeholder tagline ships a wrong thumbnail; the render must stop instead.
    path = _write(tmp_path, tagline_line + "  tagline_highlight: x\n")
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))) as exc:
        load_episode_meta(path)
    assert "episode.tagline" in str(exc.value)


def test_tagline_that_yaml_reads_as_a_bool_fails_naming_the_key(tmp_path: Path) -> None:
    # Why: 'tagline: No' parses as False. Rendering 'False' on a thumbnail is never intended.
    path = _write(tmp_path, "  tagline: No\n")
    with pytest.raises(EpisodeMetaError, match="episode.tagline") as exc:
        load_episode_meta(path)
    assert "quote" in str(exc.value)


def test_missing_file_fails_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "SIB_E99_metadata.yaml"
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


def test_unparseable_yaml_fails_naming_the_path(tmp_path: Path) -> None:
    # A colon followed by a space inside an unquoted value is a YAML syntax error.
    path = _write(tmp_path, "  tagline: Sales: hard work\n")
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


def test_highlight_is_case_insensitive_and_silent(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Why: the highlight must be found whatever the case in the metadata file.
    with caplog.at_level(logging.WARNING):
        meta = load_episode_meta(_write(tmp_path, "  tagline: Google never finishes the job\n"
                                                  "  tagline_highlight: google NEVER finishes\n"))
    assert meta.highlights == ("google NEVER finishes",)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_highlight_not_in_tagline_warns_loudly_without_raising(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Why: a stale highlight should be visible in the log, but must not block the other variants.
    with caplog.at_level(logging.WARNING):
        meta = load_episode_meta(_write(tmp_path, "  tagline: Google never finishes the job\n"
                                                  "  tagline_highlight: Yahoo\n"))
    assert meta.highlights == ("Yahoo",)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("episode.tagline_highlight" in w and "Yahoo" in w for w in warnings), warnings


def test_pipe_separated_highlights_are_split_and_stripped(tmp_path: Path) -> None:
    meta = load_episode_meta(_write(tmp_path, "  tagline: Cloudflare sees threats nobody else would\n"
                                              "  tagline_highlight: 'Cloudflare | threats'\n"))
    assert meta.highlights == ("Cloudflare", "threats")


def test_absent_highlight_means_no_highlights(tmp_path: Path) -> None:
    meta = load_episode_meta(_write(tmp_path, "  tagline: Content is king\n"))
    assert meta.highlights == ()


def test_episode_number_must_match_the_requested_episode(tmp_path: Path) -> None:
    # Why: the design script's folder and header come from argv; the YAML must describe the same episode.
    path = _write(tmp_path, "  tagline: Content is king\n", number="46")
    with pytest.raises(EpisodeMetaError, match="episode.number"):
        load_episode_meta(path, expected_number="45")


@pytest.mark.parametrize("number_line, expected", [("23.5", "23.5"), ('"23.5"', "23.5"), ("0", "0")],
                         ids=["float-like", "quoted", "zero"])
def test_episode_number_is_text_for_interludes_and_zero(tmp_path: Path, number_line: str, expected: str) -> None:
    path = tmp_path / "SIB_E23.5_metadata.yaml"
    path.write_text(f"episode:\n  number: {number_line}\n  tagline: Content is king\n", encoding="utf-8")
    assert load_episode_meta(path, expected_number=expected).number == expected


def test_guest_block_is_optional(tmp_path: Path) -> None:
    assert load_episode_meta(_write(tmp_path, "  tagline: Content is king\n")).guest is None


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.parent.name)
def test_every_tracked_episode_file_loads_with_its_yaml_tagline(path: Path) -> None:
    # Why: the rendered tagline must be the value PyYAML reads, never a placeholder.
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["episode"]["tagline"]
    meta = load_episode_meta(path, expected_number=_expected_number(path.parent.name))
    assert meta.tagline == " ".join(str(raw).split())


@pytest.mark.parametrize("path", LEGACY_MATCHED, ids=lambda p: p.parent.name)
def test_quoted_tracked_values_match_the_old_parser(path: Path) -> None:
    # Why: for files the old regex could read, the rendered text must not change.
    text = path.read_text(encoding="utf-8")
    meta = load_episode_meta(path, expected_number=_expected_number(path.parent.name))
    assert meta.tagline == LEGACY_TAGLINE.search(text).group(1)
    hm = LEGACY_HIGHLIGHT.search(text)
    expected = tuple(p.strip() for p in hm.group(1).split("|") if p.strip()) if hm else ()
    assert meta.highlights == expected


def test_design_script_renders_the_yaml_tagline_for_episode_45() -> None:
    # Why: the render itself must use the YAML value; Episode 45 has a tracked headshot, so this
    # imports the real script. The old script rendered "(missing tagline)" here.
    if not Path("/System/Library/Fonts/SFNS.ttf").exists():
        pytest.skip("SF Pro (SFNS.ttf) is macOS-only; gen_sib_exports requires it")
    sys.path.insert(0, str(REPO / "design"))
    import gen_clip_thumbnails as gct  # noqa: E402

    mod = gct.load_exports("45", "robertakang")
    assert mod.QUOTE_TAGLINE == "You can't outsource teaching"
    assert mod.QUOTE_HIGHLIGHTS == ["outsource teaching"]
