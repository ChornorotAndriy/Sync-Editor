"""Вход через GitHub OAuth и экспорт документа комнаты в Gist."""

import time
from urllib.parse import urlencode

import httpx

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API_ROOT = "https://api.github.com"
SCOPE = "gist"
TIMEOUT_SECONDS = 15.0
# Client ID не секрет: он и так виден в адресе авторизации, поэтому лежит в коде.
DEFAULT_CLIENT_ID = "Iv23likwh4JPTlSGJdDj"


class GitHubError(RuntimeError):
    """GitHub ответил ошибкой или не отдал ожидаемое поле."""


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _gist(data):
    gist_id = data.get("id")
    url = data.get("html_url")
    if not gist_id or not url:
        raise GitHubError("GitHub не вернул id и html_url gist'а")
    return {"id": gist_id, "url": url}


def _credentials(data):
    token = data.get("access_token")
    if not token:
        raise GitHubError(data.get("error_description") or "GitHub не вернул access_token")
    expires_in = data.get("expires_in")
    return {
        "token": token,
        "refresh_token": data.get("refresh_token"),
        "expires_at": time.time() + int(expires_in) if expires_in else None,
    }


class GitHubClient:
    def __init__(self, client_id="", client_secret="", transport=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self._http = httpx.Client(transport=transport, timeout=TIMEOUT_SECONDS)

    def close(self):
        self._http.close()

    def authorize_url(self, state, redirect_uri):
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": SCOPE,
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, code, redirect_uri):
        data = self._json(
            "POST",
            TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        return _credentials(data)

    def refresh(self, refresh_token):
        data = self._json(
            "POST",
            TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )
        return _credentials(data)

    def user_login(self, token):
        data = self._json("GET", f"{API_ROOT}/user", headers=_auth(token))
        login = data.get("login")
        if not login:
            raise GitHubError("GitHub не вернул login пользователя")
        return login

    def create_gist(self, token, filename, content, description):
        data = self._json(
            "POST",
            f"{API_ROOT}/gists",
            headers=_auth(token),
            json={
                "description": description,
                "public": False,
                "files": {filename: {"content": content}},
            },
        )
        return _gist(data)

    def update_gist(self, token, gist_id, filename, content):
        data = self._json(
            "PATCH",
            f"{API_ROOT}/gists/{gist_id}",
            headers=_auth(token),
            json={"files": {filename: {"content": content}}},
        )
        return _gist(data)

    def _json(self, method, url, **kwargs):
        headers = {"Accept": "application/json", "User-Agent": "sync-editor"}
        headers.update(kwargs.pop("headers", {}))
        try:
            response = self._http.request(method, url, headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as error:
            raise GitHubError(str(error)) from error
