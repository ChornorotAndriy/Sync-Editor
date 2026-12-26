import asyncio
import base64
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from .github import GitHubError
from .sessions import SESSION_TTL_SECONDS

router = APIRouter(prefix="/api")

POLL_TIMEOUT_MAX_SECONDS = 55.0
HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
SESSION_COOKIE = "sync_session"
TOKEN_REFRESH_SKEW_SECONDS = 60
ROOM_COOKIE = "sync_room"
ROOM_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GIST_URL_PATTERN = re.compile(
    r"https://gist\.github\.com/(?:[a-z0-9-]+/)?([a-f0-9]{1,64})/?(?:[?#]\S*)?", re.I | re.ASCII
)
MAX_UPDATE_BYTES = 256 * 1024
MAX_UPDATE_BASE64_CHARS = 4 * ((MAX_UPDATE_BYTES + 2) // 3)
MAX_INITIAL_UPDATES = 18


class RoomCreate(BaseModel):
    roomId: str | None = None
    initialUpdates: list[str] | None = None


class UserBody(BaseModel):
    name: str
    color: str


class PresenceBody(BaseModel):
    clientId: str
    user: UserBody


class GistSource(BaseModel):
    url: str


class GistExport(BaseModel):
    content: str
    filename: str = ""


@router.get("/health")
async def health():
    return {"status": "ok"}


def client_ip(conn) -> str:
    forwarded = conn.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return conn.client.host if conn.client else "unknown"


def display_name(session, name):
    name = (name or "").strip()
    return f"{name} ({session['login']})" if name else session["login"]


def valid_update(update):
    if not isinstance(update, str) or not update or len(update) > MAX_UPDATE_BASE64_CHARS:
        return False
    try:
        return len(base64.b64decode(update, validate=True)) <= MAX_UPDATE_BYTES
    except ValueError:
        return False


@router.post("/rooms")
async def create_room(request: Request, body: RoomCreate | None = None):
    _require_session(request)
    requested_id = body.roomId if body is not None else None
    updates = body.initialUpdates if body is not None else None
    storage = request.app.state.storage
    if updates is not None:
        if requested_id is not None:
            raise HTTPException(status_code=400, detail="импорт возможен только в новую комнату")
        if not 1 <= len(updates) <= MAX_INITIAL_UPDATES or not all(map(valid_update, updates)):
            raise HTTPException(status_code=400, detail="некорректные данные для импорта")
        if sum(map(len, updates)) > storage.max_room_bytes:
            raise HTTPException(status_code=413, detail="файл превышает лимит комнаты")
    if requested_id is not None and storage.room_exists(requested_id):
        return storage.get_room(requested_id)
    if not request.app.state.room_limiter.allow(client_ip(request)):
        raise HTTPException(status_code=429, detail="слишком много новых комнат, попробуйте позже")
    return storage.create_room(requested_id, updates)


@router.get("/rooms/{room_id}")
async def get_room(request: Request, room_id: str):
    _require_session(request)
    storage = request.app.state.storage
    storage.ensure_room(room_id)
    room = storage.get_room(room_id)
    room["clientsCount"] = request.app.state.rooms.clients_count(room_id)
    return room


@router.get("/rooms/{room_id}/history")
async def get_history(
    request: Request,
    room_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
):
    _require_session(request)
    storage = request.app.state.storage
    storage.ensure_room(room_id)
    updates = storage.get_updates_since(room_id, after, limit)
    return {"updates": updates, "lastSeq": storage.last_seq(room_id)}


@router.get("/rooms/{room_id}/presence")
async def get_presence(request: Request, room_id: str):
    _require_session(request)
    users = request.app.state.presence.get_users(room_id)
    return {"users": users}


@router.post("/rooms/{room_id}/presence")
async def post_presence(request: Request, room_id: str, body: PresenceBody):
    session = _require_session(request)
    state = request.app.state
    body.user.name = display_name(session, body.user.name)
    state.presence.update(room_id, body.clientId, body.user.model_dump())
    return {"ok": True}


@router.get("/rooms/{room_id}/poll")
async def poll(
    request: Request,
    room_id: str,
    after: int = Query(0, ge=0),
    timeout: float = Query(25.0, ge=1.0, le=POLL_TIMEOUT_MAX_SECONDS),
):
    _require_session(request)
    state = request.app.state
    updates = await state.poll.wait_updates(
        state.storage, room_id, after, timeout, HISTORY_DEFAULT_LIMIT
    )
    return {"after": after, "updates": updates}


def _redirect_uri(request: Request) -> str:
    url = request.url_for("github_callback")
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    if forwarded in ("http", "https"):
        url = url.replace(scheme=forwarded)
    return str(url)


def _is_https(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    if forwarded in ("http", "https"):
        return forwarded == "https"
    return request.url.scheme == "https"


def _require_session(request: Request):
    session_id = request.cookies.get(SESSION_COOKIE)
    session = request.app.state.sessions.get(session_id) if session_id else None
    if session is None:
        raise HTTPException(status_code=401, detail="нужен вход через GitHub")
    return session


def _access_token(app_state, session):
    expires_at = session.get("expires_at")
    if expires_at is None or time.time() + TOKEN_REFRESH_SKEW_SECONDS < expires_at:
        return session["token"]
    refresh_token = session.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=401, detail="токен истёк, нужен повторный вход через GitHub")
    try:
        credentials = app_state.github.refresh(refresh_token)
    except GitHubError as error:
        raise HTTPException(
            status_code=401, detail="не удалось обновить токен, нужен повторный вход через GitHub"
        ) from error
    session.update(credentials)
    return session["token"]


@router.get("/github/login")
async def github_login(request: Request, room: str = ""):
    state = request.app.state
    oauth_state = secrets.token_urlsafe(16)
    state.oauth_states.put(oauth_state)
    url = state.github.authorize_url(oauth_state, _redirect_uri(request))
    response = RedirectResponse(url, status_code=302)
    if ROOM_ID_PATTERN.match(room):
        response.set_cookie(
            ROOM_COOKIE,
            room,
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
        )
    return response


@router.get("/github/callback")
async def github_callback(request: Request, code: str, state: str):
    app_state = request.app.state
    if state not in app_state.oauth_states:
        raise HTTPException(status_code=400, detail="неизвестный state")
    app_state.oauth_states.pop(state)
    try:
        credentials = app_state.github.exchange_code(code, _redirect_uri(request))
        login = app_state.github.user_login(credentials["token"])
    except GitHubError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    session_id = secrets.token_urlsafe(32)
    app_state.sessions.put(session_id, {"login": login, **credentials})
    room = request.cookies.get(ROOM_COOKIE, "")
    target = f"/room/{room}" if ROOM_ID_PATTERN.match(room) else "/"
    response = RedirectResponse(target, status_code=302)
    response.set_cookie(
        SESSION_COOKIE,
        session_id,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    response.delete_cookie(ROOM_COOKIE)
    return response


@router.get("/github/me")
async def github_me(request: Request):
    return {"login": _require_session(request)["login"]}


@router.post("/github/logout")
async def github_logout(request: Request, response: Response):
    session_id = request.cookies.get(SESSION_COOKIE)
    if session_id:
        request.app.state.sessions.pop(session_id)
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@router.post("/github/gist/files")
async def gist_files(request: Request, response: Response, body: GistSource):
    session = _require_session(request)
    match = GIST_URL_PATTERN.fullmatch(body.url.strip())
    if not match:
        raise HTTPException(status_code=400, detail="вставьте ссылку вида https://gist.github.com/имя/id")
    state = request.app.state
    token = _access_token(state, session)
    try:
        result = await asyncio.to_thread(state.github.gist_files, token, match.group(1))
    except GitHubError as error:
        messages = {
            401: "нужен повторный вход через GitHub",
            403: "GitHub не разрешил доступ к gist",
            404: "gist не найден или недоступен",
            429: "слишком много запросов к GitHub, попробуйте позже",
        }
        status = error.status_code if error.status_code in messages else 502
        raise HTTPException(status, messages.get(status, "не удалось загрузить gist из GitHub")) from error
    if not any(file["content"] is not None for file in result["files"]):
        raise HTTPException(status_code=422, detail="в gist нет доступных текстовых файлов до 1 МиБ")
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/rooms/{room_id}/gist")
async def get_gist(request: Request, room_id: str):
    _require_session(request)
    return {"gist": request.app.state.storage.get_gist(room_id)}


@router.post("/rooms/{room_id}/gist")
async def export_gist(request: Request, room_id: str, body: GistExport):
    session = _require_session(request)
    state = request.app.state
    token = _access_token(state, session)
    state.storage.ensure_room(room_id)
    existing = state.storage.get_gist(room_id)
    filename = body.filename or f"{room_id}.md"
    try:
        if existing is not None and existing["owner"] == session["login"]:
            gist = state.github.update_gist(token, existing["id"], filename, body.content)
        else:
            gist = state.github.create_gist(
                token, filename, body.content, f"Sync Editor room {room_id}"
            )
    except GitHubError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    state.storage.save_gist(room_id, gist["id"], gist["url"], session["login"])
    return {"gist": state.storage.get_gist(room_id)}
