from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.github import GitHubClient
from app.main import create_app

GIST = {"id": "g1", "html_url": "https://gist.github.com/ChornorotAndriy/g1"}


def handler_factory(calls, gist_status=201):
    def handler(request):
        calls.append((request.method, request.url.path))
        path = request.url.path
        if path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "tok-1"})
        if path == "/user":
            return httpx.Response(200, json={"login": "ChornorotAndriy"})
        if path == "/gists" and request.method == "POST":
            return httpx.Response(gist_status, json=GIST if gist_status < 400 else {"message": "no"})
        if path.startswith("/gists/") and request.method == "PATCH":
            return httpx.Response(200, json=GIST)
        return httpx.Response(404, json={"message": "unexpected call"})

    return handler


@pytest.fixture
def calls():
    return []


@pytest.fixture
def github_client(tmp_path, calls):
    github = GitHubClient("client-id", "client-secret", transport=httpx.MockTransport(handler_factory(calls)))
    app = create_app(db_path=str(tmp_path / "rooms.db"), github=github)
    with TestClient(app) as test_client:
        yield test_client


def sign_in(client):
    location = client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.status_code == 302
    return response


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


def test_callback_creates_session_and_me_returns_login(github_client, calls):
    response = sign_in(github_client)
    assert response.headers["location"] == "/"
    assert "sync_session" in response.cookies
    assert github_client.get("/api/github/me").json() == {"login": "ChornorotAndriy"}
    assert ("POST", "/login/oauth/access_token") in calls
    assert ("GET", "/user") in calls


def test_state_cannot_be_reused(github_client):
    location = github_client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    params = {"code": "code-1", "state": state}
    assert github_client.get("/api/github/callback", params=params, follow_redirects=False).status_code == 302
    assert github_client.get("/api/github/callback", params=params, follow_redirects=False).status_code == 400


def test_endpoints_require_session(github_client):
    assert github_client.get("/api/github/me").status_code == 401
    assert github_client.post("/api/rooms/demo/gist", json={"content": "text"}).status_code == 401


def test_export_creates_gist_then_updates_it(github_client, calls):
    sign_in(github_client)

    created = github_client.post("/api/rooms/demo/gist", json={"content": "first", "filename": "demo.md"})
    assert created.status_code == 200
    gist = created.json()["gist"]
    assert gist["id"] == "g1"
    assert gist["owner"] == "ChornorotAndriy"
    assert ("POST", "/gists") in calls

    again = github_client.post("/api/rooms/demo/gist", json={"content": "second", "filename": "demo.md"})
    assert again.json()["gist"]["id"] == "g1"
    assert ("PATCH", "/gists/g1") in calls

    stored = github_client.get("/api/rooms/demo/gist").json()["gist"]
    assert stored["url"] == GIST["html_url"]


def test_export_uses_room_id_when_filename_missing(github_client, calls):
    sign_in(github_client)
    github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert ("POST", "/gists") in calls


def test_gist_owned_by_another_user_is_recreated(github_client, calls):
    sign_in(github_client)
    github_client.app.state.storage.save_gist("demo", "old", "https://gist.github.com/old", "someone-else")
    github_client.post("/api/rooms/demo/gist", json={"content": "text"})
    assert ("POST", "/gists") in calls
    assert ("PATCH", "/gists/old") not in calls


def test_room_without_gist_returns_null(github_client):
    assert github_client.get("/api/rooms/demo/gist").json() == {"gist": None}


def test_github_failure_becomes_502(tmp_path):
    github = GitHubClient(
        "client-id", "client-secret", transport=httpx.MockTransport(handler_factory([], gist_status=401))
    )
    app = create_app(db_path=str(tmp_path / "rooms.db"), github=github)
    with TestClient(app) as client:
        sign_in(client)
        response = client.post("/api/rooms/demo/gist", json={"content": "text"})
        assert response.status_code == 502
