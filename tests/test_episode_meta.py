"""Episode metadata loader for the thumbnail design scripts.

Why these tests exist: gen_sib_exports read tagline and tagline_highlight with regexes that
matched only double-quoted values, while the pipeline writes the YAML through PyYAML, which
emits plain scalars. Every episode whose tagline was not double-quoted rendered the literal
text "(missing tagline)" with no highlight. These tests pin the values to what the YAML
means, and make a missing tagline a hard failure instead of a silent placeholder.
"""
from __future__ import annotations

import logging
import os
import re
import stat
import sys
import threading
import time
import types
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import episode_meta
from scripts.podcast_lib.episode_meta import EpisodeMetaError, load_episode_meta

REPO = Path(__file__).resolve().parent.parent
EPISODES = REPO / "episodes"
TRACKED = sorted(EPISODES.glob("Episode*/SIB_E*_metadata.yaml"))

# The pre-fix parser, kept here as the oracle for values it could read (double-quoted ones).
LEGACY_TAGLINE = re.compile(r'^\s+tagline:\s*"([^"]+)"', re.MULTILINE)
LEGACY_HIGHLIGHT = re.compile(r'^\s+tagline_highlight:\s*"([^"]*)"', re.MULTILINE)
# The only tracked episodes whose tagline was double-quoted. A repo change that moves one of
# these to plain scalars must update this set on purpose, not shrink the oracle silently.
EXPECTED_QUOTED = frozenset({"Episode00", "Episode01", "Episode02", "Episode23.5"})
LEGACY_MATCHED = [p for p in TRACKED if LEGACY_TAGLINE.search(p.read_text(encoding="utf-8"))]
ORACLE_PATHS = [p for p in TRACKED if p.parent.name in EXPECTED_QUOTED]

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


def _meta_file(tmp_path: Path, tagline: str, highlight: str | None = None, *, guest: object = None) -> Path:
    """Write a metadata file with PyYAML so quoting never gets in the way of the value under test."""
    episode: dict = {"number": 46, "tagline": tagline}
    if highlight is not None:
        episode["tagline_highlight"] = highlight
    if guest is not None:
        episode["guest"] = guest
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "episode": episode}, allow_unicode=True), encoding="utf-8")
    return path


def _expected_number(folder_name: str) -> str:
    n = folder_name.removeprefix("Episode")
    return str(int(n)) if n.isdigit() else n


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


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
    warnings = _warnings(caplog)
    assert any("episode.tagline_highlight" in w and "Yahoo" in w for w in warnings), warnings


@pytest.mark.parametrize(
    "tagline, phrase, whole_word",
    [
        ("I hated the term NFT", "hate", False),        # substring of 'hated', not a whole word
        ("Freedom matters", "free", False),             # substring of 'Freedom'
        ("teaching matters", "teach", False),           # substring of 'teaching'
        ("party", "art", False),
        ("Cloud5G is here", "5G", False),               # preceded by a word character
        ("Google never finishes the job", "never finishes", True),
        ("Ship it, then fix.", "Ship it", True),        # comma boundary
        ('He said "free" today', "free", True),         # quote boundary
        ("a well-known fact", "well", True),            # hyphen boundary
        ("the don't stop", "don", True),                # apostrophe boundary
        ("only 6% of them", "6%", True),                # phrase ends in a symbol
    ],
    ids=["hate-in-hated", "free-in-freedom", "teach-in-teaching", "art-in-party", "5G-in-Cloud5G",
         "whole-phrase", "comma", "quotes", "hyphen", "apostrophe", "percent"],
)
def test_highlight_warns_exactly_when_the_renderer_would_not_paint_it(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, tagline: str, phrase: str, whole_word: bool) -> None:
    # Why: the loader and the renderer must agree on whether a highlight paints. A substring-only check
    # stayed silent for 'hate' in 'hated' while the render drew no highlight.
    assert (episode_meta.highlight_pattern(phrase).search(tagline) is not None) == whole_word
    with caplog.at_level(logging.WARNING):
        meta = load_episode_meta(_meta_file(tmp_path, tagline, phrase))
    assert meta.highlights == (phrase,)
    assert bool(_warnings(caplog)) == (not whole_word), _warnings(caplog)


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.parent.name)
def test_every_tracked_highlight_paints_in_the_renderer(path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Why: a tracked highlight the renderer cannot match draws no highlight; that must never ship silently.
    with caplog.at_level(logging.WARNING):
        meta = load_episode_meta(path, expected_number=_expected_number(path.parent.name))
    for phrase in meta.highlights:
        assert episode_meta.highlight_pattern(phrase).search(meta.tagline), phrase
    assert _warnings(caplog) == []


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


@pytest.mark.parametrize(
    "guest, key",
    [
        ({"full_name": 123, "short_title": "T", "company": "C"}, "episode.guest.full_name"),
        ({"full_name": "N", "short_title": "T"}, "episode.guest.company"),
        ({"full_name": "N", "short_title": "T", "company": ""}, "episode.guest.company"),
        (["a"], "episode.guest"),
    ],
    ids=["non-string-name", "missing-company", "empty-company", "not-a-mapping"],
)
def test_malformed_guest_is_dropped_with_a_warning_and_never_fails_the_tagline(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, guest: object, key: str) -> None:
    # Why: the renderer takes guest name and title from Hugo .md, so odd YAML guest data must not stop a render.
    with caplog.at_level(logging.WARNING):
        meta = load_episode_meta(_meta_file(tmp_path, "Content is king", guest=guest))
    assert meta.tagline == "Content is king"
    assert meta.guest is None
    assert any(key in w for w in _warnings(caplog)), _warnings(caplog)


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.parent.name)
def test_every_tracked_episode_file_loads_with_its_yaml_tagline(path: Path) -> None:
    # Why: the rendered tagline must be the value PyYAML reads, never a placeholder.
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["episode"]["tagline"]
    meta = load_episode_meta(path, expected_number=_expected_number(path.parent.name))
    assert meta.tagline == " ".join(str(raw).split())


def test_legacy_oracle_matches_exactly_the_expected_quoted_episodes() -> None:
    # Why: if the set of quoted files changes, the oracle must be updated on purpose.
    assert {p.parent.name for p in LEGACY_MATCHED} == EXPECTED_QUOTED


def test_oracle_has_a_case_for_every_expected_episode() -> None:
    # Why: an empty parametrization skips instead of failing; a shrunken oracle must fail here.
    assert {p.parent.name for p in ORACLE_PATHS} == EXPECTED_QUOTED


@pytest.mark.parametrize("path", ORACLE_PATHS, ids=lambda p: p.parent.name)
def test_quoted_tracked_values_match_the_old_parser(path: Path) -> None:
    # Why: for files the old regex could read, the rendered text must not change.
    text = path.read_text(encoding="utf-8")
    meta = load_episode_meta(path, expected_number=_expected_number(path.parent.name))
    assert meta.tagline == LEGACY_TAGLINE.search(text).group(1)
    hm = LEGACY_HIGHLIGHT.search(text)
    expected = tuple(p.strip() for p in hm.group(1).split("|") if p.strip()) if hm else ()
    assert meta.highlights == expected


# ---- untrusted or unreadable files --------------------------------------------------------

def _os_shim(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> None:
    """Replace the loader's module-level `os` with a namespace that delegates to the real os unless overridden.

    Only the loader's reference changes; pytest keeps the real os module.
    """
    names = ("open", "fstat", "read", "close", "O_RDONLY", "O_NONBLOCK")
    shim = types.SimpleNamespace(**{n: getattr(os, n) for n in names})
    for name, value in overrides.items():
        setattr(shim, name, value)
    monkeypatch.setattr(episode_meta, "os", shim)


def _lying_fstat(size: int):
    """An fstat that reports `size` for the open file, to simulate growth after a small size was seen."""
    real_fstat = os.fstat

    def fstat(fd: int) -> types.SimpleNamespace:
        return types.SimpleNamespace(st_mode=real_fstat(fd).st_mode, st_size=size)

    return fstat


def test_file_over_the_cap_is_refused_before_it_is_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Why: a 60 MB metadata file took about 11 s to parse; an over-cap file must be refused before any read or parse.
    path = tmp_path / "SIB_E46_metadata.yaml"
    with path.open("wb") as f:
        f.truncate(60 * 1024 * 1024)  # sparse: no disk blocks are allocated
    reads: list[int] = []
    parsed: list[object] = []
    real_read = os.read
    _os_shim(monkeypatch, read=lambda fd, n: reads.append(n) or real_read(fd, n))
    monkeypatch.setattr(yaml, "safe_load", lambda *a, **k: parsed.append(a))
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))) as exc:
        load_episode_meta(path)
    assert reads == [] and parsed == []
    assert str(episode_meta.MAX_METADATA_BYTES) in str(exc.value)


def _padded(tmp_path: Path, size: int) -> Path:
    body = b"schema_version: 1\nepisode:\n  number: 46\n  tagline: Content is king\n# "
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_bytes(body + b"x" * (size - len(body)))
    return path


def test_growth_between_the_size_check_and_the_read_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Why: a file that looked small at the size check but holds more when read must not be parsed past the cap.
    path = _padded(tmp_path, episode_meta.MAX_METADATA_BYTES + 100)
    _os_shim(monkeypatch, fstat=_lying_fstat(10))
    parsed: list[object] = []
    monkeypatch.setattr(yaml, "safe_load", lambda *a, **k: parsed.append(a))
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))) as exc:
        load_episode_meta(path)
    assert "grew past" in str(exc.value)
    assert parsed == []


def test_every_read_is_bounded_by_the_cap_plus_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Why: the cap bounds memory only if each read asks for a bounded size and the total returned stays bounded.
    path = _padded(tmp_path, episode_meta.MAX_METADATA_BYTES + 100)
    real_read = os.read
    requested: list[int] = []
    returned: list[int] = []

    def spy(fd: int, n: int) -> bytes:
        requested.append(n)
        out = real_read(fd, n)
        returned.append(len(out))
        return out

    _os_shim(monkeypatch, fstat=_lying_fstat(10), read=spy)
    with pytest.raises(EpisodeMetaError, match="grew past"):
        load_episode_meta(path)
    assert max(requested) <= episode_meta.MAX_METADATA_BYTES + 1
    assert sum(returned) <= episode_meta.MAX_METADATA_BYTES + 1


def test_file_exactly_at_the_cap_is_accepted(tmp_path: Path) -> None:
    path = _padded(tmp_path, episode_meta.MAX_METADATA_BYTES)
    assert path.stat().st_size == episode_meta.MAX_METADATA_BYTES
    assert load_episode_meta(path).tagline == "Content is king"


def test_file_one_byte_over_the_cap_is_refused(tmp_path: Path) -> None:
    path = _padded(tmp_path, episode_meta.MAX_METADATA_BYTES + 1)
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


def test_alias_bomb_within_the_cap_loads_in_bounded_time(tmp_path: Path) -> None:
    # Why: nested aliases must not blow up parse time. Under the cap, PyYAML shares alias targets, so
    # nine levels of nine-way aliases load in milliseconds. The budget is generous to avoid CI flakes.
    lines = ["l0: &l0 [x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 9):
        lines.append(f"l{i}: &l{i} [" + ", ".join([f"*l{i - 1}"] * 9) + "]")
    body = ("schema_version: 1\n" + "\n".join(lines)
            + "\nepisode: {number: 46, tagline: Content is king, x: *l8}\n")
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text(body, encoding="utf-8")
    assert path.stat().st_size < episode_meta.MAX_METADATA_BYTES
    started = time.perf_counter()
    meta = load_episode_meta(path)
    elapsed = time.perf_counter() - started
    assert meta.tagline == "Content is king"
    assert elapsed < 2.0, f"alias bomb took {elapsed:.2f}s"


def test_deeply_nested_yaml_fails_as_an_episode_meta_error(tmp_path: Path) -> None:
    # Why: PyYAML hits Python's recursion limit on deep nesting; that RecursionError must not escape.
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_text("episode:\n  number: 46\n  tagline: Content is king\n  deep: "
                    + "[" * 5000 + "]" * 5000 + "\n", encoding="utf-8")
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


@pytest.mark.parametrize("stage", ["open", "fstat", "read"])
@pytest.mark.parametrize("exc_type", [PermissionError, IsADirectoryError, FileNotFoundError, OSError],
                         ids=lambda t: t.__name__)
def test_unreadable_file_raises_an_episode_meta_error_naming_the_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, exc_type: type[OSError]) -> None:
    # Why: the documented contract is EpisodeMetaError naming the file, not a bare OSError, at every read step.
    path = _meta_file(tmp_path, "Content is king")

    def unreadable(*_args: object, **_kwargs: object) -> object:
        raise exc_type(13, "simulated failure")

    _os_shim(monkeypatch, **{stage: unreadable})
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))) as exc:
        load_episode_meta(path)
    assert isinstance(exc.value.__cause__, exc_type)


def test_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    # Why: opening a FIFO for reading blocks until a writer appears; the loader must refuse it without hanging.
    fifo = tmp_path / "SIB_E46_metadata.yaml"
    os.mkfifo(fifo)
    outcome: dict[str, BaseException] = {}

    def run() -> None:
        try:
            load_episode_meta(fifo)
        except BaseException as exc:  # recorded and asserted below, not swallowed
            outcome["exc"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "the loader blocked on a FIFO"
    assert isinstance(outcome.get("exc"), EpisodeMetaError) and "regular file" in str(outcome["exc"])


def test_character_device_is_refused_without_being_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Why: a device can be unbounded or block on read; a non-regular descriptor is refused before any read.
    path = _meta_file(tmp_path, "Content is king")
    reads: list[int] = []
    real_read = os.read
    _os_shim(monkeypatch,
             fstat=lambda fd: types.SimpleNamespace(st_mode=stat.S_IFCHR | 0o600, st_size=0),
             read=lambda fd, n: reads.append(n) or real_read(fd, n))
    with pytest.raises(EpisodeMetaError, match="regular file"):
        load_episode_meta(path)
    assert reads == []


def test_symlink_to_a_regular_file_is_read_as_before(tmp_path: Path) -> None:
    # Why: tracked metadata may be a symlink (tests/test_yaml_io.py writes through one), so links must keep working.
    store = tmp_path / "store"
    store.mkdir()
    real = store / "SIB_E46_metadata.yaml"
    real.write_text(E46_TEXT, encoding="utf-8")
    link = tmp_path / "SIB_E46_metadata.yaml"
    link.symlink_to(real)
    assert load_episode_meta(link, expected_number="46").tagline == "I went for the money, and found a career"


def test_non_utf8_file_fails_naming_the_file(tmp_path: Path) -> None:
    # Why: undecodable bytes must surface as EpisodeMetaError naming the file, not a raw UnicodeDecodeError.
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_bytes(b"episode: {number: 46, tagline: caf\xe9}\n")
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))) as exc:
        load_episode_meta(path)
    assert "UTF-8" in str(exc.value)


def test_empty_file_fails_naming_the_file(tmp_path: Path) -> None:
    # Why: an empty file has no episode mapping; it must fail with the file named, not return an empty meta.
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.write_bytes(b"")
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


def test_directory_in_place_of_the_file_fails_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "SIB_E46_metadata.yaml"
    path.mkdir()
    with pytest.raises(EpisodeMetaError, match=re.escape(str(path))):
        load_episode_meta(path)


# ---- guarantee comments name their tests -------------------------------------------------

def test_guarantee_comments_name_tests_that_exist() -> None:
    # Why: a comment that names a test which is gone asserts a guarantee nobody checks.
    this_file = Path(__file__).read_text(encoding="utf-8")
    script_src = (REPO / "design" / "gen_sib_exports.py").read_text(encoding="utf-8")
    loader_src = (REPO / "scripts" / "podcast_lib" / "episode_meta.py").read_text(encoding="utf-8")
    def names_in(source: str) -> set[str]:
        found: set[str] = set()
        for block in source.split("Enforced by")[1:]:
            # A block runs to the end of its docstring or comment paragraph; it may list several tests.
            found.update(re.findall(r"\btest_\w+\b(?!\.)", block.split('"""')[0].split("\n\n")[0]))
        return found

    # The script must name its own guarantee's test, not rely on the loader's docstring.
    assert "test_missing_or_empty_tagline_fails_loudly" in names_in(script_src)
    named = names_in(script_src) | names_in(loader_src)
    for name in named:
        assert re.search(rf"^def {name}\(", this_file, re.MULTILINE), name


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
    # Why: the loader and the renderer share one matcher, so they cannot drift apart.
    assert mod._hl_re is episode_meta.highlight_pattern
