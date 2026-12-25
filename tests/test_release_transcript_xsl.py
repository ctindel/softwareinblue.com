"""The Podtrac feed transform adds <podcast:transcript> from the committed manifest.

Why it matters: this XSL is the only place the tag can come from (the Anchor feed has none), and apps read the
transformed feed. It must add the tag only for episodes whose file is really published (a tag pointing at a 404
makes Apple drop the whole transcript), and never duplicate a tag the host itself emits.
"""
from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytestmark = [pytest.mark.real_process,
              pytest.mark.skipif(shutil.which("xsltproc") is None, reason="xsltproc not installed")]

REPO = Path(__file__).resolve().parent.parent
XSL_SRC = REPO / "hugosite" / "anchor-podtrac-rss-transform.xsl"
PODCAST = "{https://podcastindex.org/namespace/1.0}"

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:podcast="https://podcastindex.org/namespace/1.0" version="2.0">
<channel><title>SIB</title>
<item><title>E46</title><guid isPermaLink="false">guid-46</guid><enclosure url="https://anchor.fm/a/46.mp3" length="1" type="audio/mpeg"/></item>
<item><title>E45</title><guid isPermaLink="false">guid-45</guid><enclosure url="https://anchor.fm/a/45.mp3" length="1" type="audio/mpeg"/></item>
<item><title>E44</title><guid isPermaLink="false">guid-44</guid><enclosure url="https://anchor.fm/a/44.mp3" length="1" type="audio/mpeg"/>
<podcast:transcript url="https://host.example/e44.srt" type="application/x-subrip"/></item>
</channel></rss>
"""
MANIFEST = """<?xml version="1.0"?>
<transcripts>
<transcript guid="guid-46" episode="46" file="episode46.vtt" type="text/vtt" language="en"/>
<transcript guid="guid-44" episode="44" file="episode44.vtt" type="text/vtt" language="en"/>
</transcripts>
"""


def _transform(tmp_path: Path, manifest: str | None = MANIFEST) -> ET.Element:
    """Run the repo's XSL from a copy of the hugosite layout, exactly as amplify.yml does (cwd = hugosite)."""
    site = tmp_path / "hugosite"
    (site / "static" / "transcripts").mkdir(parents=True)
    shutil.copy(XSL_SRC, site / XSL_SRC.name)
    if manifest is not None:
        (site / "static" / "transcripts" / "transcripts.xml").write_text(manifest)
    src = tmp_path / "anchor.xml"
    src.write_text(FEED)
    out = subprocess.run(["xsltproc", "--nonet", XSL_SRC.name, str(src)], cwd=site, capture_output=True,
                         text=True, check=True)
    return ET.fromstring(out.stdout)


def _items(root: ET.Element) -> dict[str, ET.Element]:
    return {it.findtext("guid"): it for it in root.find("channel").findall("item")}


def test_a_listed_episode_gets_its_transcript_tag_with_the_www_url(tmp_path):
    item = _items(_transform(tmp_path))["guid-46"]
    tags = item.findall(PODCAST + "transcript")
    assert len(tags) == 1
    assert tags[0].attrib == {"url": "https://www.softwareinblue.com/transcripts/episode46.vtt",
                              "type": "text/vtt", "language": "en"}


def test_an_unlisted_episode_gets_no_tag_so_no_link_can_404(tmp_path):
    assert _items(_transform(tmp_path))["guid-45"].findall(PODCAST + "transcript") == []


def test_a_transcript_tag_already_in_the_host_feed_is_kept_and_not_duplicated(tmp_path):
    tags = _items(_transform(tmp_path))["guid-44"].findall(PODCAST + "transcript")
    assert [t.get("url") for t in tags] == ["https://host.example/e44.srt"]


def test_the_enclosure_rewrite_is_unchanged(tmp_path):
    enc = _items(_transform(tmp_path))["guid-46"].find("enclosure")
    assert enc.get("url") == "https://dts.podtrac.com/redirect.m4a/anchor.fm/a/46.mp3"


def test_an_empty_manifest_changes_nothing_and_a_missing_one_still_builds(tmp_path):
    root = _transform(tmp_path / "a", "<transcripts/>")
    assert all(not it.findall(PODCAST + "transcript") for g, it in _items(root).items() if g != "guid-44")
    # a build must not break if the manifest file is absent: transcripts are an addition, not a requirement
    root = _transform(tmp_path / "b", None)
    assert len(_items(root)) == 3
