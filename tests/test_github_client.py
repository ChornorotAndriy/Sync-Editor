import time

import httpx
import pytest

from app.github import GitHubClient, GitHubError


def client_with(handler):
    return GitHubClient("client-id", "client-secret", transport=httpx.MockTransport(handler))


def test_authorize_url_carries_client_scope_and_state():
    url = client_with(lambda request: httpx.Response(200)).authorize_url(
        "state-1", "http://127.0.0.1:8000/api/github/callback"
    )
    assert url.startswith("https://github.com/login/oauth/authorize?")
    assert "client_id=client-id" in url
    assert "scope=gist" in url
    assert "state=state-1" in url
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8000%2Fapi%2Fgithub%2Fcallback" in url


def test_exchange_code_sends_secret_and_returns_credentials():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        return httpx.Response(
            200, json={"access_token": "tok-1", "refresh_token": "ref-1", "expires_in": 28800}
        )

    credentials = client_with(handler).exchange_code("code-1", "http://localhost/cb")
    assert credentials["token"] == "tok-1"
    assert credentials["refresh_token"] == "ref-1"
    assert credentials["expires_at"] > time.time()
    assert seen["url"] == "https://github.com/login/oauth/access_token"
    assert "client_secret=client-secret" in seen["body"]
    assert "code=code-1" in seen["body"]


def test_credentials_without_expiry_have_no_deadline():
    client = client_with(lambda request: httpx.Response(200, json={"access_token": "tok-1"}))
    credentials = client.exchange_code("code-1", "http://localhost/cb")
    assert credentials["expires_at"] is None
    assert credentials["refresh_token"] is None


def test_refresh_sends_grant_type_and_returns_new_credentials():
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return httpx.Response(
            200, json={"access_token": "tok-2", "refresh_token": "ref-2", "expires_in": 28800}
        )

    credentials = client_with(handler).refresh("ref-1")
    assert credentials["token"] == "tok-2"
    assert credentials["refresh_token"] == "ref-2"
    assert "grant_type=refresh_token" in seen["body"]
    assert "refresh_token=ref-1" in seen["body"]
    assert "client_secret=client-secret" in seen["body"]


def test_refresh_reports_github_error():
    client = client_with(
        lambda request: httpx.Response(200, json={"error_description": "refresh token expired"})
    )
    with pytest.raises(GitHubError, match="refresh token expired"):
        client.refresh("ref-1")


def test_exchange_code_reports_github_error_description():
    client = client_with(
        lambda request: httpx.Response(200, json={"error_description": "bad verification code"})
    )
    with pytest.raises(GitHubError, match="bad verification code"):
        client.exchange_code("code-1", "http://localhost/cb")


def test_user_login_reads_login_field():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer tok-1"
        assert str(request.url) == "https://api.github.com/user"
        return httpx.Response(200, json={"login": "ChornorotAndriy"})

    assert client_with(handler).user_login("tok-1") == "ChornorotAndriy"


def test_create_gist_is_private_and_returns_id_and_url():
    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.github.com/gists"
        payload = request.read()
        assert b'"public":false' in payload.replace(b" ", b"")
        return httpx.Response(201, json={"id": "g1", "html_url": "https://gist.github.com/g1"})

    gist = client_with(handler).create_gist("tok-1", "demo.md", "text", "room demo")
    assert gist == {"id": "g1", "url": "https://gist.github.com/g1"}


def test_update_gist_patches_existing_id():
    def handler(request):
        assert request.method == "PATCH"
        assert str(request.url) == "https://api.github.com/gists/g1"
        return httpx.Response(200, json={"id": "g1", "html_url": "https://gist.github.com/g1"})

    assert client_with(handler).update_gist("tok-1", "g1", "demo.md", "text")["id"] == "g1"


def test_gist_without_id_is_an_error():
    client = client_with(lambda request: httpx.Response(201, json={"html_url": "https://x"}))
    with pytest.raises(GitHubError):
        client.create_gist("tok-1", "demo.md", "text", "room demo")


def test_http_error_becomes_github_error():
    client = client_with(lambda request: httpx.Response(401, json={"message": "Bad credentials"}))
    with pytest.raises(GitHubError):
        client.user_login("tok-1")
