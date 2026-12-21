"""Two Buffer accounts: their keys, their channels, and the ledger names that keep them apart.

Why: account a (LinkedIn, YouTube) and account b (X, Instagram, later Facebook) are separate Buffer logins. Each key
must come from its own variable, a key must never be printed, a missing optional channel is "not connected" rather
than a failure, and a channel key on one account can never be recorded as if it were on the other.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import secrets_env
from tests.buffer_fakes import CH_IG, CH_X, CHANNELS_B, KEY_B, ORG_B, TEST_KEY, FakeBuffer

REAL_CLIENT = bc.BufferClient
KEY_A_NEW = "bfr-test-NEWA-0123456789abcdef"
KEY_A_LEGACY = "bfr-test-LEGACY-0123456789abcdef"
ORG_A = "65b9457bf5c1ac6d38341f09"


def env_file(tmp_path: Path, lines: list[str], mode: int = 0o600) -> Path:
    path = tmp_path / ".env"
    path.write_text("\n".join(lines) + "\n")
    path.chmod(mode)
    return path


@pytest.fixture(autouse=True)
def _no_real_env(monkeypatch):
    for name in secrets_env.BUFFER_KEY_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_account_a_reads_its_new_name_before_the_legacy_one(tmp_path):
    path = env_file(tmp_path, [f"BUFFER_API_KEY={KEY_A_LEGACY}", f"CHAD_TINDEL_NET_BUFFER_API_KEY={KEY_A_NEW}"])
    assert bc.load_key(path, account="a") == KEY_A_NEW


def test_account_a_falls_back_to_the_legacy_name_only_when_the_new_one_is_absent(tmp_path):
    """Why: BUFFER_API_KEY is still read by things outside this branch, so it keeps working for account a."""
    path = env_file(tmp_path, [f"BUFFER_API_KEY={KEY_A_LEGACY}"])
    assert bc.load_key(path) == KEY_A_LEGACY


def test_account_b_reads_only_its_own_name(tmp_path):
    """Why: the legacy key is account a's. Account b must never be sent it, or a post could go to the wrong login."""
    path = env_file(tmp_path, [f"BUFFER_API_KEY={KEY_A_LEGACY}", f"CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY={KEY_B}"])
    assert bc.load_key(path, account="b") == KEY_B
    legacy_only = tmp_path / "legacy" / ".env"
    legacy_only.parent.mkdir()
    legacy_only.write_text(f"BUFFER_API_KEY={KEY_A_LEGACY}\n")
    legacy_only.chmod(0o600)
    with pytest.raises(bc.BufferError, match="CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY"):
        bc.load_key(legacy_only, account="b")


def test_a_missing_key_error_names_the_variables_and_never_a_value(tmp_path):
    path = env_file(tmp_path, ["HF_TOKEN=unrelated"])
    with pytest.raises(bc.BufferError) as info:
        bc.load_key(path, account="b")
    assert "CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY" in str(info.value)
    assert "unrelated" not in str(info.value)


def test_an_unknown_account_is_refused_not_defaulted(tmp_path):
    with pytest.raises(bc.BufferError, match="unknown Buffer account"):
        bc.load_key(env_file(tmp_path, []), account="c")


def test_the_process_environment_wins_for_the_account_name(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY", "from-the-shell")
    assert bc.load_key(env_file(tmp_path, [f"CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY={KEY_B}"]), account="b") == \
        "from-the-shell"


def test_the_two_copies_of_the_key_names_agree():
    """Why: secrets_env (the scrub list the release engine uses) and buffer_client (the reader) each name the keys.
    If they drift, a key could be read by one and copied into a child process by the other."""
    assert bc.KEY_NAMES == frozenset(secrets_env.BUFFER_KEY_NAMES)
    assert secrets_env.BUFFER_KEY_NAMES[1] == "BUFFER_API_KEY"
    assert set(secrets_env.BUFFER_KEY_NAMES) <= secrets_env.READ_ONLY_KEYS


def test_no_buffer_key_reaches_a_child_process_environment():
    env = secrets_env.subprocess_env(environ={**{n: "x" for n in secrets_env.BUFFER_KEY_NAMES}, "PATH": "/bin"})
    assert not set(env) & set(secrets_env.BUFFER_KEY_NAMES)


def test_resolve_org_reads_the_organizationid_shape_live_account_b_answers_with():
    """Why: live account b answers with organizationId, not id. Reading only id made the whole account unusable."""
    fake = FakeBuffer()
    fake.accounts = [{"organizationId": ORG_B, "name": "My Organization", "limits": {"scheduledPosts": 10}}]
    with bc.BufferClient(KEY_B, transport=fake.transport(), sleep=lambda s: None) as c:
        org_id, org = bc.resolve_org(c)
    assert org_id == ORG_B and org["limits"]["scheduledPosts"] == 10


def test_resolve_org_still_reads_id_for_the_existing_shape():
    fake = FakeBuffer()
    with bc.BufferClient(TEST_KEY, transport=fake.transport(), sleep=lambda s: None) as c:
        assert bc.resolve_org(c)[0] == ORG_A


def _client_for(fake: FakeBuffer, key: str = KEY_B) -> bc.BufferClient:
    return bc.BufferClient(key, transport=fake.transport(), sleep=lambda s: None)


def test_account_b_channels_are_found_and_facebook_not_connected_is_not_an_error():
    """Why: Facebook is added to account b later. Until then it must be reported as not connected, and the X and
    Instagram channels must still resolve."""
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B]
    with _client_for(fake) as c:
        chans = bc.resolve_channels(c, ORG_B, ("x", "instagram", "facebook"))
    assert chans["x"].id == CH_X and chans["instagram"].id == CH_IG
    assert "facebook" not in chans


def test_a_missing_required_channel_on_account_b_is_an_error_naming_it():
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B if c["service"] != "twitter"]
    with _client_for(fake) as c, pytest.raises(bc.ChannelError, match="X profile softwareinblue"):
        bc.resolve_channels(c, ORG_B, ("x",))


def test_account_a_channels_are_not_looked_for_on_account_b():
    """Why: resolving a's keys against b's channel list must not pick up b's channels by accident."""
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B]
    with _client_for(fake) as c, pytest.raises(bc.ChannelError, match="YouTube"):
        bc.resolve_channels(c, ORG_B, ("youtube",))


def test_channel_accounts_and_record_keys():
    """Why: account a's ledger names stay as they were (linkedin_page_V), so posts recorded before the second account
    are still skipped; account b's are prefixed, so the same clip can never collide across accounts."""
    assert bc.account_of("linkedin_page") == "a" and bc.account_of("youtube") == "a"
    assert bc.account_of("x") == "b" and bc.account_of("instagram") == "b" and bc.account_of("facebook") == "b"
    assert bc.record_key("linkedin_page", "V") == "linkedin_page_V"
    assert bc.record_key("youtube", "V") == "youtube_V"
    assert bc.record_key("x", "V") == "b_x_V"
    assert bc.record_key("instagram", "H") == "b_instagram_H"
    with pytest.raises(bc.BufferError):
        bc.account_of("tiktok")


def test_a_channel_key_belongs_to_exactly_one_account():
    keys = [s.key for s in bc.CHANNEL_SPECS]
    assert len(keys) == len(set(keys))
    assert {s.account for s in bc.CHANNEL_SPECS} == {"a", "b"}


def test_a_drive_file_scheduled_on_account_b_is_still_in_use(monkeypatch):
    """Why: the Drive unshare check must see account b's scheduled posts too. A file that only account b uses must
    not be treated as unused, or it would be made private under a post that is still queued."""
    from scripts.podcast_lib import drive_share
    from tests.buffer_fakes import FAR_FUTURE

    fake_a, fake_b = FakeBuffer(), FakeBuffer()
    fake_b.channels = [dict(c) for c in CHANNELS_B]
    fake_b.accounts = [{"organizationId": ORG_B, "name": "My Organization", "limits": {"scheduledPosts": 10}}]
    fake_b.posts = [{"id": "postB1", "channelId": CH_X, "text": "clip", "dueAt": FAR_FUTURE, "status": "scheduled",
                     "assets": [{"video": {"url": drive_share.direct_url("FILE1")}}]}]
    monkeypatch.setattr(bc, "load_key", lambda *a, account="a", **k: KEY_B if account == "b" else TEST_KEY)
    monkeypatch.setattr(bc, "BufferClient", lambda key, **kw: REAL_CLIENT(
        key, transport=(fake_b if key == KEY_B else fake_a).transport(), sleep=lambda s: None))
    assert drive_share._scheduled_refs("FILE1") == ["postB1"]
    assert drive_share._scheduled_refs("OTHER") == []


def test_an_unreadable_account_means_drive_cannot_say_nothing_uses_the_file(monkeypatch):
    """Why: if account b cannot be asked, the answer is unknown (None), never 'unused'."""
    from scripts.podcast_lib import drive_share

    def no_b(*a, account="a", **k):
        if account == "b":
            raise bc.BufferError("no key for b")
        return TEST_KEY
    monkeypatch.setattr(bc, "load_key", no_b)
    monkeypatch.setattr(bc, "BufferClient", lambda key, **kw: REAL_CLIENT(
        key, transport=FakeBuffer().transport(), sleep=lambda s: None))
    assert drive_share._scheduled_refs("FILE1") is None


def _facebook_page(name: str, channel_id: str) -> dict:
    return {"id": channel_id, "name": name, "displayName": name, "service": "facebook", "type": "page",
            "isDisconnected": False, "isLocked": False}


def test_a_facebook_page_that_is_not_the_show_page_is_never_picked():
    """Why: X and Instagram resolve to the softwareinblue channel by name. Facebook matched any page, so an unrelated
    page on account b would have been posted to as if it were the show's. It must be reported as not connected."""
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B] + [_facebook_page("Some Other Page", "fbother")]
    with _client_for(fake) as c:
        chans = bc.resolve_channels(c, ORG_B, ("facebook",))
    assert "facebook" not in chans


def test_the_facebook_page_named_softwareinblue_is_the_one_resolved():
    fake = FakeBuffer()
    fake.channels = [dict(c) for c in CHANNELS_B] + [_facebook_page("Some Other Page", "fbother"),
                                                     _facebook_page("softwareinblue", "fbshow")]
    with _client_for(fake) as c:
        chans = bc.resolve_channels(c, ORG_B, ("facebook",))
    assert chans["facebook"].id == "fbshow"
