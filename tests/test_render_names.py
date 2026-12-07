"""D1 and D2 file names carry their highlight color (owner, 2026-12-07), and nothing points at a name that the
generator does not write.

Why: `d1/x.png` and `d2/x.png` differ only in a folder; a hand upload or a consumer on the wrong folder shipped red.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

from scripts.podcast_lib import episode_schema, render_names, spotify_cloak_upload
from scripts.podcast_lib.commands import publish_episode_youtube
from scripts.podcast_lib.release import steps

REPO = Path(__file__).resolve().parent.parent


def _generator_constant(name: str):
    """Read a literal from the generator without importing it (the import needs macOS fonts)."""
    tree = ast.parse((REPO / "design/gen_sib_exports.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in gen_sib_exports.py")


def _generated_names() -> set[str]:
    sizes = [t[0] for t in _generator_constant("RENDER_TARGETS") + _generator_constant("PROFILE_PIC_SIZES")]
    return {f"{v}/{render_names.render_filename(v, n)}" for v in _generator_constant("VARIANTS") for n in sizes}


def test_d1_and_d2_names_carry_the_color_and_other_variants_do_not_change():
    assert render_names.render_filename("d1", "thumbnail-youtube-1920x1080") == "thumbnail-youtube-1920x1080-red.png"
    assert render_names.render_filename("d2", "podcast-cover-3000x3000") == "podcast-cover-3000x3000-blue.png"
    assert render_names.render_filename("w1", "podcast-cover-3000x3000") == "podcast-cover-3000x3000.png"
    names = _generated_names()
    assert "d1/short-tiktok-1080x1920-red.png" in names and "d2/profilepic-tiktok-200x200-blue.png" in names
    assert not [n for n in names if n.startswith(("d1/", "d2/")) and not n.endswith(("-red.png", "-blue.png"))]


def _consumer_paths(tmp_path: Path) -> dict[str, Path]:
    gen = tmp_path / "design" / "generated" / "Episode46"

    class Ctx:
        repo, episode = tmp_path, 46

    return {
        "publish-episode-youtube default": publish_episode_youtube._default_thumbnail(46),
        "youtube settings": Path(episode_schema.youtube_settings({"episode": {"number": 46}}).thumbnail),
        "release thumbnail": steps._thumb(Ctx()),
        "release spotify cover": steps._spotify_cover(Ctx()),
        "spotify upload cover": spotify_cloak_upload._cover_default(46),
        "spotify upload thumbnail": spotify_cloak_upload._thumbnail_default(46),
        "thumbnail helper": render_names.blue_thumbnail(gen),
        "cover helper": render_names.blue_cover(gen),
    }


def test_every_consumer_points_at_a_blue_file_the_generator_writes(tmp_path):
    names = _generated_names()
    for who, path in _consumer_paths(tmp_path).items():
        rel = f"{path.parent.name}/{path.name}"
        assert rel in names, f"{who}: {rel} is not a generated name"
        assert rel.startswith("d2/") and rel.endswith("-blue.png"), f"{who}: {rel}"


def _tracked(*paths: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", *paths], cwd=REPO, capture_output=True, text=True, check=True)
    return [p for p in out.stdout.split("\0") if p]


@pytest.mark.real_process
def test_no_tracked_text_names_a_d_render_that_the_generator_does_not_write():
    """Covers the files that cannot be imported: skills, docs, galleries, site content, other scripts."""
    names = _generated_names()
    bad = []
    for rel in _tracked(".claude", "design", "docs", "scripts", "hugosite/content", "hugosite/layouts",
                        "hugosite/static/img/episode/*.html"):
        if rel.startswith("docs/superpowers/") or not rel.endswith((".py", ".md", ".html", ".yaml", ".toml", ".sh")):
            continue  # dated plans record what was true then
        for m in re.finditer(r"(?<![\w-])d[12]/[\w.<>{}-]+?\.png", (REPO / rel).read_text()):
            if m.group(0) not in names:
                bad.append(f"{rel}: {m.group(0)}")
    assert not bad, bad[:10]


@pytest.mark.real_process
def test_no_consumer_builds_a_d_render_path_by_hand():
    """A literal "d1" / "d2" followed by a file name bypasses render_names and can miss the color."""
    bad = [rel for rel in _tracked("scripts", "design") if rel.endswith(".py")
           and re.search(r"""["']d[12]["']\s*/\s*["']""", (REPO / rel).read_text())]
    assert not bad, bad


@pytest.mark.real_process
def test_committed_d_renders_carry_the_color_and_gallery_references_exist():
    committed = [p for p in _tracked("hugosite/static/img/episode") if re.search(r"/d[12]/", p)]
    assert committed
    assert not [p for p in committed if not p.endswith("-blue.png" if "/d2/" in p else "-red.png")]
    for rel in _tracked("hugosite/static/img/episode/*.html"):
        for ref in re.findall(r'(?:src|href)="(d[12]/[^"]+)"', (REPO / rel).read_text()):
            assert ((REPO / rel).parent / ref).is_file(), f"{rel}: {ref}"
