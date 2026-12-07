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
    token_path.parent.mkdir(parents=True, mode=0o700)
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


def test_a_thumbnail_url_on_a_foreign_host_is_never_requested(tmp_path):
    """The guard is defence in depth; the check itself refuses a foreign thumbnail host first (UNCHECKED)."""
    thumb = tmp_path / "t.png"
    thumb.write_bytes(gradient())
    video = Fake().video
    video["snippet"]["thumbnails"] = {"maxres": {"url": "https://evil.example/x.png", "width": 9, "height": 9}}
    fake = Fake(video=video)
    report = yv.check_video(expected(thumbnail=thumb), VID, fake, ACCESS)
    assert {c.field: c.status for c in report.checks}["thumbnail"] == "UNCHECKED"
    assert not any("evil.example" in c[1] for c in fake.calls)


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


# ---- F-11 / F-6: the token directory ----------------------------------------------------------------

def test_save_token_tightens_an_existing_wide_directory(token_path):
    token_path.parent.mkdir(parents=True)
    os.chmod(token_path.parent, 0o755)
    yv.save_token(token_path, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_at": 1.0})
    assert stat.S_IMODE(token_path.parent.stat().st_mode) == 0o700


def test_save_token_refuses_a_symlinked_directory(token_path, tmp_path):
    real = tmp_path / "realdir"
    real.mkdir(mode=0o700)
    token_path.parent.symlink_to(real)
    with pytest.raises(yv.AuthSetupError, match="directory"):
        yv.save_token(token_path, {"access_token": ACCESS})
    assert list(real.iterdir()) == []


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o705])
def test_load_token_refuses_a_group_or_world_accessible_directory(token_path, mode):
    write_token(token_path, expires_at=1.0)
    os.chmod(token_path.parent, mode)
    with pytest.raises(yv.AuthSetupError, match="chmod 700"):
        yv.load_token(token_path)


# ---- F-3: token-shaped strings are scrubbed even when not passed in ------------------------------------

@pytest.mark.parametrize("secret", [
    "ya29.a0AfH6SMBxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "1//0gAbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
    "GOCSPX-AbCdEfGhIjKlMnOpQrStUv",
    "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlLXZhbHVl",
    "4/0AX4XfWhAbCdEfGhIjKlMnOpQrStUvWx",
])
def test_scrub_removes_token_shapes_without_being_told_the_value(secret):
    out = yv.scrub(f"oops: {secret} happened")
    assert secret not in out and "oops" in out
    assert secret not in yv.scrub_lines(f"a\n{secret}\nb")


def test_scrub_removes_bearer_values():
    assert "abc123XYZ" not in yv.scrub("Authorization: Bearer abc123XYZ-def")
    assert "abc123XYZ" not in yv.scrub("sent Bearer abc123XYZ-def to host")


def test_scrub_leaves_ordinary_text_alone():
    assert yv.scrub("Episode 46 | Jenny White: 1:00:08 on 2026-12-08") == "Episode 46 | Jenny White: 1:00:08 on 2026-12-08"


# ---- F-4: the real urllib client, against a loopback server --------------------------------------------

import http.server
import threading


class _Server:
    def __init__(self):
        outer = self
        self.paths = []
        self.auth = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.paths.append(self.path)
                outer.auth.append(self.headers.get("Authorization"))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/landed")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"x" * 5000 if self.path == "/big" else b"ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def server():
    s = _Server()
    yield s
    s.close()


def test_urllib_http_does_not_follow_redirects(server):
    r = yv.urllib_http("GET", server.base + "/redirect", {})
    assert r.status == 302
    assert server.paths == ["/redirect"]  # the Location was never requested (a bearer would have travelled with it)


def test_urllib_http_never_sends_a_bearer_to_a_non_google_host(server):
    yv.urllib_http("GET", server.base + "/x", {"Authorization": "Bearer secret-value", "Accept": "x"})
    assert server.auth == [None]


def test_urllib_http_caps_the_body_it_reads(server, monkeypatch):
    monkeypatch.setattr(yv, "MAX_THUMB_BYTES", 100)
    r = yv.urllib_http("GET", server.base + "/big", {})
    assert len(r.body) == 101  # cap + 1, enough for the caller to see it was too large


def test_urllib_http_uses_a_timeout(server, monkeypatch):
    import urllib.request
    seen = {}
    real = urllib.request.OpenerDirector.open

    def spy(self, req, data=None, timeout=None):
        seen["timeout"] = timeout
        return real(self, req, data, timeout) if timeout is not None else real(self, req, data)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", spy)
    yv.urllib_http("GET", server.base + "/x", {})
    assert seen["timeout"] == 30


# ---- F-7: the loopback listener ----------------------------------------------------------------------------

def test_listener_ignores_redirects_with_the_wrong_state_and_keeps_waiting():
    import urllib.request
    lst = yv.LoopbackListener()
    lst.set_expected_state("right")
    result = {}
    t = threading.Thread(target=lambda: result.update(lst.wait_for_redirect(10)))
    t.start()
    try:
        urllib.request.urlopen(lst.redirect_uri + "/?error=access_denied&state=forged", timeout=5).read()
        urllib.request.urlopen(lst.redirect_uri + "/?code=abc&state=right", timeout=5).read()
        t.join(10)
    finally:
        lst.close()
    assert result["code"] == ["abc"]


def test_login_tells_the_listener_which_state_to_expect(token_path, client_file):
    seen = {}

    class L(FakeListener):
        def set_expected_state(self, s):
            seen["state"] = s

    listener = L(lambda st: {"code": [CODE], "state": [st]})
    http = TokenHttp(200, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3599})

    def open_url(url):
        listener.state = parse_qs(urlsplit(url).query)["state"][0]

    yv.login(http, client_file, token_path, open_url=open_url, listener=listener, now=lambda: 1.0)
    assert seen["state"] == listener.state


# ---- round 2: the scrub shapes are enforced by their own regexes, at their boundaries -----------------------

@pytest.mark.parametrize("text,hit", [
    ("ya29.12345678", True), ("ya29.1234567", False),
    ("1//" + "a" * 16, True), ("1//" + "a" * 15, False),
    ("GOCSPX-12345678", True), ("GOCSPX-1234567", False),
    ("eyJabcdef.abcdef.abcdef", True), ("eyJabcde.abcdef.abcdef", False),
    ("eyJabcdef.abcde.abcdef", False), ("eyJabcdef.abcdef.abcde", False),
    ("4/" + "A" * 20, True), ("4/" + "A" * 19, False),
    ("Bearer abcdef", True), ("Bearer abcde", False),
])
def test_each_token_shape_regex_matches_exactly_from_its_minimum_length(text, hit):
    assert any(rx.search(text) for rx in yv._TOKEN_SHAPES) is hit


def test_a_date_or_fraction_is_not_taken_for_an_auth_code():
    assert not any(rx.search("on 4/20 and 14/2026 and 1//2") for rx in yv._TOKEN_SHAPES)
