"""Every create_post payload the publish code can build must validate against Buffer's own input schema.

Why: the schema is vendored from Buffer's tools/list (tests/fixtures/buffer_create_post.schema.json). If Buffer
changes a field, or our builder drifts from it, this fails before any write is attempted. Nothing is sent to Buffer.
"""
from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from scripts.podcast_lib import buffer_client as bc

SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "buffer_create_post.schema.json").read_text())
DUE = "2031-01-10T10:00:00-05:00"
CHANNEL = "65b945d33769a83b9642f62f"
URL = "https://drive.usercontent.google.com/download?id=abc123&export=download"


def _check(payload: dict) -> None:
    jsonschema.validate(payload, SCHEMA, cls=jsonschema.Draft202012Validator)


def test_the_vendored_schema_is_the_create_post_tool():
    assert SCHEMA["required"] and "channelId" in SCHEMA["properties"] and "dueAt" in SCHEMA["properties"]


def test_a_text_only_scheduled_post_validates():
    _check(bc.build_create_args(channel_id=CHANNEL, text="hello", due_at=DUE))


def test_a_linkedin_video_post_with_the_drive_url_validates():
    _check(bc.build_create_args(channel_id=CHANNEL, text="clip", due_at=DUE,
                                assets=bc.linkedin_video_assets(URL)))


def test_a_youtube_post_with_its_metadata_validates():
    meta = bc.youtube_metadata("Title", "Description", privacy="public", category_id="22", short=True)
    _check(bc.build_create_args(channel_id=CHANNEL, text="desc", due_at=DUE, metadata=meta,
                                assets=bc.linkedin_video_assets(URL)))


def test_a_payload_with_a_bad_channel_id_is_rejected_by_the_schema():
    """Negative control: the schema really checks, so the positive tests mean something."""
    with pytest.raises(jsonschema.ValidationError):
        _check(bc.build_create_args(channel_id="not-an-id", text="x", due_at=DUE))


def test_a_scheduled_payload_always_carries_a_due_time():
    """Why: the schema does not require dueAt (its prose says customScheduled needs it), so the builder must set it:
    a post without it would be queued or published, never scheduled for the chosen time."""
    built = bc.build_create_args(channel_id=CHANNEL, text="x", due_at=DUE)
    assert built["mode"] == "customScheduled" and built["dueAt"] == DUE


def test_an_x_video_post_validates():
    """Account b's X channel: a video clip, no per-service metadata."""
    from tests.buffer_fakes import CH_X
    _check(bc.build_create_args(channel_id=CH_X, text="clip", due_at=DUE, assets=bc.linkedin_video_assets(URL)))


def test_an_instagram_reel_with_its_metadata_validates():
    """Instagram needs metadata.instagram with type and shouldShareToFeed (the schema's required pair)."""
    from tests.buffer_fakes import CH_IG
    meta = {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    _check(bc.build_create_args(channel_id=CH_IG, text="clip", due_at=DUE, metadata=meta,
                                assets=bc.linkedin_video_assets(URL)))


def test_a_facebook_reel_with_its_metadata_validates():
    meta = {"facebook": {"type": "reel"}}
    _check(bc.build_create_args(channel_id=CHANNEL, text="clip", due_at=DUE, metadata=meta,
                                assets=bc.linkedin_video_assets(URL)))
