from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.github import GitHubClient
from app.main import create_app
from app.sessions import TTLStore

GIST = {"id": "g1", "html_url": "https://gist.github.com/ChornorotAndriy/g1"}
TOKEN = {"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 28800}
REFRESHED = {"access_token": "tok-2", "refresh_token": "ref-2", "expires_in": 28800}


class Recorder:
    def __init__(self):
        self.calls = []
        self.auth = []
        self.refresh_bodies = []


def handler_factory(recorder, gist_status=201, token=None, refresh_status=200):
    def handler(request):
        path = request.url.path
        recorder.calls.append((request.method, path))
        if path == "/login/oauth/access_token":
            body = request.content.decode()
            if "grant_type=refresh_token" in body:
                recorder.refresh_bodies.append(body)
                if refresh_status >= 400:
                    return httpx.Response(refresh_status, json={"error": "bad_refresh_token"})
                return httpx.Response(200, json=REFRESHED)
            return httpx.Response(200, json=token if token is not None else TOKEN)
        if path == "/user":
            return httpx.Response(200, json={"login": "ChornorotAndriy"})
        if path == "/gists" or path.startswith("/gists/"):
            recorder.auth.append(request.headers.get("Authorization"))
            if gist_status >= 400:
                return httpx.Response(gist_status, json={"message": "no"})
            return httpx.Response(201 if request.method == "POST" else 200, json=GIST)
        return httpx.Response(404, json={"message": "unexpected call"})

    return handler


@pytest.fixture
def recorder():
    return Recorder()


def build_client(tmp_path, recorder, **kwargs):
    github = GitHubClient(
        "client-id", "client-secret", transport=httpx.MockTransport(handler_factory(recorder, **kwargs))
    )
    return create_app(db_path=str(tmp_path / "rooms.db"), github=github)


@pytest.fixture
def github_client(tmp_path, recorder):
    with TestClient(build_client(tmp_path, recorder)) as test_client:
        yield test_client


def sign_in(client):
    location = client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.status_code == 302
    return response


def current_session(client):
    session_id = client.cookies.get("sync_session")
    return client.app.state.sessions.get(session_id)


def cookie_header(response, name):
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header
    return None


def test_login_redirects_to_github_with_state(github_client):
    response = github_client.get("/api/github/login", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://github.com/login/oauth/authorize?")
    query = parse_qs(urlparse(location).query)
    assert query["client_id"] == ["client-id"]
    assert query["scope"] == ["gist"]
    assert query["state"][0] in github_client.app.state.oauth_states


def test_callback_rejects_unknown_state(github_client):
    response = github_client.get(
        "/api/github/callback", params={"code": "code-1", "state": "forged"}, follow_redirects=False
    )
    assert response.status_code == 400


def test_callback_creates_session_and_me_returns_login(github_client, recorder):
    response = sign_in(github_client)
    assert response.headers["location"] == "/"
    assert "sync_session" in response.cookies
    assert github_client.get("/api/github/me").json() == {"login": "ChornorotAndriy"}
    assert ("POST", "/login/oauth/access_token") in recorder.calls
    assert ("GET", "/user") in recorder.calls


def test_session_keeps_refresh_token_and_expiry(github_client):
    sign_in(github_client)
    session = current_session(github_client)
    assert session["refresh_token"] == "ref-1"
    assert session["expires_at"] > 0


def test_session_cookie_is_secure_behind_https(github_client):
    location = github_client.get(
        "/api/github/login", headers={"X-Forwarded-Proto": "https"}, follow_redirects=False
    ).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = github_client.get(
        "/api/github/callback",
        params={"code": "code-1", "state": state},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    header = cookie_header(response, "sync_session")
    assert header is not None
    assert "Secure" in header


def test_session_cookie_is_not_secure_over_http(github_client):
    response = sign_in(github_client)
    header = cookie_header(response, "sync_session")
    assert header is not None
    assert "Secure" not in header


def test_room_cookie_is_secure_behind_https(github_client):
    response = github_client.get(
        "/api/github/login",
        params={"room": "demo"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    header = cookie_header(response, "sync_room")
    assert header is not None
    assert "Secure" in header


def test_logout_clears_session_and_cookie(github_client):
    sign_in(github_client)
    session_id = github_client.cookies.get("sync_session")
    response = github_client.post("/api/github/logout")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert github_client.app.state.sessions.get(session_id) is None
    assert github_client.get("/api/github/me").status_code == 401
    header = cookie_header(response, "sync_session")
    assert header is not None
    assert "max-age=0" in header.lower()


def test_logout_without_session_is_ok(github_client):
    response = github_client.post("/api/github/logout")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_state_cannot_be_reused(github_client):
    location = github_client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    params = {"code": "code-1", "state": state}
    assert github_client.get("/api/github/callback", params=params, follow_redirects=False).status_code == 302
    assert github_client.get("/api/github/callback", params=params, follow_redirects=False).status_code == 400


def test_expired_session_is_rejected(github_client):
    github_client.app.state.sessions = TTLStore(-1, 100)
    sign_in(github_client)
    assert github_client.get("/api/github/me").status_code == 401


def test_expired_oauth_state_is_rejected(github_client):
    github_client.app.state.oauth_states = TTLStore(-1, 100)
    location = github_client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = github_client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.status_code == 400


def test_endpoints_require_session(github_client):
    assert github_client.get("/api/github/me").status_code == 401
    assert github_client.post("/api/rooms/demo/gist", json={"content": "text"}).status_code == 401


def test_export_creates_gist_then_updates_it(github_client, recorder):
    sign_in(github_client)

    created = github_client.post("/api/rooms/demo/gist", json={"content": "first", "filename": "demo.md"})
    assert created.status_code == 200
    gist = created.json()["gist"]
    assert gist["id"] == "g1"
    assert gist["owner"] == "ChornorotAndriy"
    assert ("POST", "/gists") in recorder.calls

    again = github_client.post("/api/rooms/demo/gist", json={"content": "second", "filename": "demo.md"})
    assert again.json()["gist"]["id"] == "g1"
    assert ("PATCH", "/gists/g1") in recorder.calls

    stored = github_client.get("/api/rooms/demo/gist").json()["gist"]
    assert stored["url"] == GIST["html_url"]


def test_export_uses_room_id_when_filename_missing(github_client, recorder):
    sign_in(github_client)
    github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert ("POST", "/gists") in recorder.calls


def test_gist_owned_by_another_user_is_recreated(github_client, recorder):
    sign_in(github_client)
    github_client.app.state.storage.save_gist("demo", "old", "https://gist.github.com/old", "someone-else")
    github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert ("POST", "/gists") in recorder.calls
    assert ("PATCH", "/gists/old") not in recorder.calls


def test_room_without_gist_returns_null(github_client):
    sign_in(github_client)
    assert github_client.get("/api/rooms/demo/gist").json() == {"gist": None}


def test_github_failure_becomes_502(tmp_path, recorder):
    with TestClient(build_client(tmp_path, recorder, gist_status=401)) as client:
        sign_in(client)
        assert client.post("/api/rooms/demo/gist", json={"content": "text"}).status_code == 502


def test_expired_token_is_refreshed_before_export(github_client, recorder):
    sign_in(github_client)
    current_session(github_client)["expires_at"] = 0

    response = github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert response.status_code == 200
    assert len(recorder.refresh_bodies) == 1
    assert "refresh_token=ref-1" in recorder.refresh_bodies[0]
    assert recorder.auth[-1] == "Bearer tok-2"
    session = current_session(github_client)
    assert session["token"] == "tok-2"
    assert session["refresh_token"] == "ref-2"


def test_fresh_token_is_not_refreshed(github_client, recorder):
    sign_in(github_client)
    github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert recorder.refresh_bodies == []
    assert recorder.auth[-1] == "Bearer tok-1"


def test_token_without_expiry_never_refreshes(tmp_path, recorder):
    with TestClient(build_client(tmp_path, recorder, token={"access_token": "tok-1"})) as client:
        sign_in(client)
        assert current_session(client)["expires_at"] is None
        client.post("/api/rooms/demo/gist", json={"content": "text"})
        assert recorder.refresh_bodies == []


def test_failed_refresh_asks_to_sign_in_again(tmp_path, recorder):
    with TestClient(build_client(tmp_path, recorder, refresh_status=401)) as client:
        sign_in(client)
        current_session(client)["expires_at"] = 0
        response = client.post("/api/rooms/demo/gist", json={"content": "text"})
        assert response.status_code == 401
        assert "повторный вход" in response.json()["detail"]


def test_expired_token_without_refresh_token_asks_to_sign_in(github_client):
    sign_in(github_client)
    session = current_session(github_client)
    session["expires_at"] = 0
    session["refresh_token"] = None
    assert github_client.post("/api/rooms/demo/gist", json={"content": "text"}).status_code == 401


def test_login_with_room_remembers_where_to_return(github_client):
    response = github_client.get(
        "/api/github/login", params={"room": "demo"}, follow_redirects=False
    )
    assert response.status_code == 302
    assert response.cookies.get("sync_room") == "demo"


def test_callback_returns_to_the_origin_room(github_client):
    location = github_client.get(
        "/api/github/login", params={"room": "demo"}, follow_redirects=False
    ).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = github_client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.headers["location"] == "/room/demo"
    assert "sync_room" not in github_client.cookies


def test_callback_ignores_a_tampered_room_cookie(github_client):
    github_client.cookies.set("sync_room", "../../evil")
    location = github_client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = github_client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.headers["location"] == "/"


def test_login_without_room_sets_no_return_cookie(github_client):
    response = github_client.get("/api/github/login", follow_redirects=False)
    assert "sync_room" not in response.cookies


def test_callback_uri_uses_forwarded_proto_behind_proxy(github_client):
    response = github_client.get(
        "/api/github/login", headers={"X-Forwarded-Proto": "https"}, follow_redirects=False
    )
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"][0].startswith("https://")
    assert query["redirect_uri"][0].endswith("/api/github/callback")


def test_callback_uri_ignores_unknown_forwarded_proto(github_client):
    response = github_client.get(
        "/api/github/login", headers={"X-Forwarded-Proto": "ftp"}, follow_redirects=False
    )
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"][0].startswith("http://")
