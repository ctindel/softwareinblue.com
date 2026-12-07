"""OAuth, token file safety, the read-only request guard and the scrubber of the YouTube verifier.

No network: HTTP is an injected fake. Token values here are made up; the point of the tests is that they
never reach output or an exception message, and that the token file is refused when others could read it.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.podcast_lib import youtube_verify as yv
from tests.test_youtube_verify import CHANNEL, VID, Fake, expected, gradient

ACCESS = "ya29.ACCESSTOKENVALUE0123456789"
REFRESH = "1//0gREFRESHTOKENVALUE0123456789"
NEWACCESS = "ya29.NEWACCESSTOKENVALUE987654321"
CODE = "4/0AUTHCODEVALUE0123456789abcdef"


@pytest.fixture
def client_file(tmp_path: Path) -> Path:
    p = tmp_path / "client.json"
    p.write_text(json.dumps({"installed": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "GOCSPX-clientsecretvalue123"}}))
    return p


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return tmp_path / "cfg" / "token.json"


def write_token(path: Path, *, expires_at: float, mode: int = 0o600) -> None:
    yv.save_token(path, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_at": expires_at})
    os.chmod(path, mode)


class TokenHttp:
    def __init__(self, status=200, body=None):
        self.calls = []
        self.status = status
        self.body = body if body is not None else {"access_token": NEWACCESS, "expires_in": 3599, "token_type": "Bearer"}

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, headers, body))
        return yv.HttpResponse(self.status, json.dumps(self.body).encode())


# ---- token file -------------------------------------------------------------------------------

def test_missing_token_refuses_with_the_one_time_setup_steps(token_path, client_file):
    with pytest.raises(yv.AuthSetupError) as e:
        yv.load_token(token_path)
    msg = str(e.value)
    for needle in ("Desktop app", "YouTube Data API v3", "Testing", "SIB_YOUTUBE_OAUTH_CLIENT", "login", "test user"):
        assert needle in msg


def test_save_token_is_atomic_0600_in_a_0700_directory(token_path):
    yv.save_token(token_path, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_at": 1.0})
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_path.parent.stat().st_mode) == 0o700
    assert [p.name for p in token_path.parent.iterdir()] == ["token.json"]  # no temp file left behind
    yv.save_token(token_path, {"access_token": "other", "refresh_token": REFRESH, "expires_at": 2.0})
    assert yv.load_token(token_path)["access_token"] == "other"


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o644, 0o666, 0o700 | 0o040])
def test_group_or_world_accessible_token_is_refused(token_path, mode):
    write_token(token_path, expires_at=1.0, mode=mode)
    with pytest.raises(yv.AuthSetupError, match="chmod 600"):
        yv.load_token(token_path)


def test_symlinked_token_is_refused(token_path, tmp_path):
    real = tmp_path / "real.json"
    write_token(real, expires_at=1.0)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.symlink_to(real)
    # match the message text, not the word: pytest's tmp_path for this test already contains "symlink"
    with pytest.raises(yv.AuthSetupError, match="is a symlink; refusing to read a token through it"):
        yv.load_token(token_path)
    with pytest.raises(yv.AuthSetupError, match="is a symlink; refusing to write a token through it"):
        yv.save_token(token_path, {"access_token": "x"})


def test_error_for_a_bad_token_file_does_not_contain_its_secrets(token_path):
    write_token(token_path, expires_at=1.0, mode=0o644)
    with pytest.raises(yv.AuthSetupError) as e:
        yv.load_token(token_path)
    assert ACCESS not in str(e.value) and REFRESH not in str(e.value)


def test_corrupt_token_json_is_refused(token_path):
    token_path.parent.mkdir(parents=True)
    token_path.write_text("{not json")
    os.chmod(token_path, 0o600)
    with pytest.raises(yv.AuthSetupError, match="login"):
        yv.load_token(token_path)


# ---- refresh ----------------------------------------------------------------------------------

def test_valid_token_is_used_without_any_request(token_path, client_file):
    write_token(token_path, expires_at=10_000.0)
    http = TokenHttp()
    assert yv.get_access_token(http, token_path, client_file, now=lambda: 1_000.0) == ACCESS
    assert http.calls == []


def test_expired_token_is_refreshed_with_a_post_to_the_token_endpoint_and_saved(token_path, client_file):
    write_token(token_path, expires_at=500.0)
    http = TokenHttp()
    got = yv.get_access_token(http, token_path, client_file, now=lambda: 1_000.0)
    assert got == NEWACCESS
    (method, url, _, body), = http.calls
    assert (method, url) == ("POST", "https://oauth2.googleapis.com/token")
    form = parse_qs(body.decode())
    assert form["grant_type"] == ["refresh_token"] and form["refresh_token"] == [REFRESH]
    assert form["client_id"] == ["cid.apps.googleusercontent.com"]
    saved = yv.load_token(token_path)
    assert saved["access_token"] == NEWACCESS and saved["refresh_token"] == REFRESH
    assert saved["expires_at"] == pytest.approx(1_000.0 + 3599)
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


def test_token_expiring_within_a_minute_is_refreshed(token_path, client_file):
    write_token(token_path, expires_at=1_030.0)
    http = TokenHttp()
    assert yv.get_access_token(http, token_path, client_file, now=lambda: 1_000.0) == NEWACCESS


def test_failed_refresh_says_to_log_in_again_and_never_echoes_secrets(token_path, client_file):
    write_token(token_path, expires_at=1.0)
    http = TokenHttp(400, {"error": "invalid_grant", "error_description": f"Bad {REFRESH} and {ACCESS}"})
    with pytest.raises(yv.AuthSetupError) as e:
        yv.get_access_token(http, token_path, client_file, now=lambda: 1_000.0)
    msg = str(e.value)
    assert "login" in msg and "400" in msg
    assert REFRESH not in msg and ACCESS not in msg


def test_missing_client_env_gives_setup_steps(monkeypatch, token_path):
    monkeypatch.delenv("SIB_YOUTUBE_OAUTH_CLIENT", raising=False)
    write_token(token_path, expires_at=1.0)
    with pytest.raises(yv.AuthSetupError, match="SIB_YOUTUBE_OAUTH_CLIENT"):
        yv.get_access_token(TokenHttp(), token_path, None, now=lambda: 1_000.0)


# ---- login ------------------------------------------------------------------------------------

class FakeListener:
    redirect_uri = "http://127.0.0.1:54321"

    def __init__(self, params=None):
        self.params = params
        self.state = None

    def wait_for_redirect(self, timeout):
        return self.params(self.state) if callable(self.params) else self.params

    def close(self):
        pass


def run_login(token_path, client_file, params, http=None, capsys=None):
    opened = []
    http = http or TokenHttp(200, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3599})
    listener = FakeListener(params)

    def open_url(url):
        opened.append(url)
        listener.state = parse_qs(urlsplit(url).query)["state"][0]

    yv.login(http, client_file, token_path, open_url=open_url, listener=listener, now=lambda: 1_000.0)
    return http, opened


def test_login_uses_readonly_scope_pkce_and_stores_the_token_0600(token_path, client_file, capsys):
    http, opened = run_login(token_path, client_file, lambda st: {"code": [CODE], "state": [st]})
    q = parse_qs(urlsplit(opened[0]).query)
    assert q["scope"] == ["https://www.googleapis.com/auth/youtube.readonly"]
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    assert q["redirect_uri"] == ["http://127.0.0.1:54321"]
    (method, url, _, body), = http.calls
    assert (method, url) == ("POST", yv.TOKEN_URL)
    form = parse_qs(body.decode())
    assert form["code"] == [CODE] and form["grant_type"] == ["authorization_code"] and form["code_verifier"][0]
    saved = yv.load_token(token_path)
    assert saved["refresh_token"] == REFRESH and stat.S_IMODE(token_path.stat().st_mode) == 0o600
    out = capsys.readouterr()
    for secret in (CODE, ACCESS, REFRESH, "GOCSPX-clientsecretvalue123"):
        assert secret not in out.out + out.err


def test_login_rejects_a_redirect_with_the_wrong_state(token_path, client_file):
    with pytest.raises(yv.AuthSetupError, match="state"):
        run_login(token_path, client_file, {"code": [CODE], "state": ["forged"]})
    assert not token_path.exists()


def test_login_reports_consent_denied_without_storing(token_path, client_file):
    with pytest.raises(yv.AuthSetupError, match="access_denied"):
        run_login(token_path, client_file, lambda st: {"error": ["access_denied"], "state": [st]})
    assert not token_path.exists()


def test_login_without_a_refresh_token_is_refused(token_path, client_file):
    http = TokenHttp(200, {"access_token": ACCESS, "expires_in": 3599})
    with pytest.raises(yv.AuthSetupError, match="refresh"):
        run_login(token_path, client_file, lambda st: {"code": [CODE], "state": [st]}, http=http)
    assert not token_path.exists()


# ---- read-only guard --------------------------------------------------------------------------

@pytest.mark.parametrize("method,url", [
    ("GET", "https://www.googleapis.com/youtube/v3/videos?part=snippet&id=x"),
    ("GET", "https://www.googleapis.com/youtube/v3/commentThreads?part=id&videoId=x&maxResults=1"),
    ("GET", "https://i.ytimg.com/vi/x/maxresdefault.jpg"),
    ("POST", "https://oauth2.googleapis.com/token"),
])
def test_guard_allows_exactly_the_read_requests(method, url):
    yv.assert_read_only(method, url)


@pytest.mark.parametrize("method,url", [
    ("POST", "https://www.googleapis.com/youtube/v3/videos?part=snippet"),
    ("PUT", "https://www.googleapis.com/youtube/v3/videos?part=snippet"),
    ("DELETE", "https://www.googleapis.com/youtube/v3/videos?id=x"),
    ("POST", "https://www.googleapis.com/youtube/v3/comments"),
    ("POST", "https://www.googleapis.com/youtube/v3/commentThreads"),
    ("GET", "https://www.googleapis.com/youtube/v3/channels?part=id&mine=true"),
    ("GET", "https://www.googleapis.com/upload/youtube/v3/videos"),
    ("GET", "http://www.googleapis.com/youtube/v3/videos"),
    ("GET", "https://evil.example.com/youtube/v3/videos"),
    ("GET", "https://i.ytimg.com.evil.example/x.jpg"),
    ("GET", "https://www.googleapis.com@evil.example/youtube/v3/videos"),
    ("GET", "https://oauth2.googleapis.com/token"),
    ("POST", "https://oauth2.googleapis.com/revoke"),
])
def test_guard_refuses_everything_else(method, url):
    with pytest.raises(yv.GuardError):
        yv.assert_read_only(method, url)


def test_a_full_run_only_sends_allowed_read_requests_and_the_bearer_only_to_the_api(tmp_path):
    thumb = tmp_path / "t.png"
    thumb.write_bytes(gradient())
    fake = Fake()
    yv.check_video(expected(thumbnail=thumb), VID, fake, ACCESS)
    assert fake.calls
    for method, url, headers in fake.calls:
        yv.assert_read_only(method, url)
        assert method == "GET"
        has_bearer = "Authorization" in headers
        assert has_bearer == (urlsplit(url).hostname == "www.googleapis.com")
    paths = sorted(urlsplit(c[1]).path for c in fake.calls if urlsplit(c[1]).hostname == "www.googleapis.com")
    assert paths == ["/youtube/v3/commentThreads", "/youtube/v3/videos"]


def test_check_video_cannot_be_talked_into_a_write_through_a_thumbnail_url(tmp_path):
    thumb = tmp_path / "t.png"
    thumb.write_bytes(gradient())
    video = Fake().video
    video["snippet"]["thumbnails"] = {"maxres": {"url": "https://evil.example/x.png", "width": 9, "height": 9}}
    with pytest.raises(yv.GuardError):
        yv.check_video(expected(thumbnail=thumb), VID, Fake(video=video), ACCESS)


# ---- scrubber ---------------------------------------------------------------------------------

def test_scrub_removes_a_known_token_and_credential_shapes():
    text = f"failed with {ACCESS} and Authorization: Bearer {REFRESH}"
    out = yv.scrub(text, [ACCESS, REFRESH])
    assert ACCESS not in out and REFRESH not in out


def test_api_error_that_echoes_the_token_never_reaches_the_exception():
    class Echo:
        def __call__(self, method, url, headers, body=None):
            return yv.HttpResponse(401, json.dumps({"error": {"message": f"bad credential {ACCESS}"}}).encode())

    with pytest.raises(yv.VerifyError) as e:
        yv.check_video(expected(), VID, Echo(), ACCESS)
    assert ACCESS not in str(e.value) and "401" in str(e.value)


def test_rendered_report_never_contains_the_token():
    video = Fake().video
    video["snippet"]["title"] = f"leaked {ACCESS}"
    report = yv.check_video(expected(), VID, Fake(video=video), ACCESS)
    assert ACCESS not in yv.scrub(report.render(), [ACCESS])
    assert ACCESS not in yv.scrub(json.dumps(report.to_json(episode=46, video_id=VID)), [ACCESS])


def test_default_channel_constant_is_the_show_channel():
    assert yv.DEFAULT_CHANNEL_ID == CHANNEL
