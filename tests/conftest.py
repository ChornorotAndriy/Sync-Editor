from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.github import GitHubClient
from app.main import create_app


def _github_handler(request):
    path = request.url.path
    if path == "/login/oauth/access_token":
        return httpx.Response(200, json={"access_token": "tok-1"})
    if path == "/user":
        return httpx.Response(200, json={"login": "ChornorotAndriy"})
    return httpx.Response(404, json={"message": "unexpected call"})


@pytest.fixture
def github_mock():
    return GitHubClient("client-id", "client-secret", transport=httpx.MockTransport(_github_handler))


def sign_in(test_client):
    location = test_client.get("/api/github/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    response = test_client.get(
        "/api/github/callback", params={"code": "code-1", "state": state}, follow_redirects=False
    )
    assert response.status_code == 302
    return response


@pytest.fixture
def anon_client(tmp_path):
    app = create_app(db_path=str(tmp_path / "rooms.db"))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client(tmp_path, github_mock):
    app = create_app(db_path=str(tmp_path / "rooms.db"), github=github_mock)
    with TestClient(app) as test_client:
        sign_in(test_client)
        yield test_client


@pytest.fixture
def storage(client):
    return client.app.state.storage
