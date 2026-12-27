import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from . import api, ws
from .github import DEFAULT_CLIENT_ID, GitHubClient
from .limits import ROOM_CREATE_MAX, ROOM_CREATE_WINDOW_SECONDS, RateLimiter
from .polling import PollHub
from .presence import PresenceStore
from .rooms import RoomRegistry
from .sessions import (
    MAX_OAUTH_STATES,
    MAX_SESSIONS,
    OAUTH_STATE_TTL_SECONDS,
    SESSION_TTL_SECONDS,
    SessionStore,
    TTLStore,
)
from .storage import (
    MAX_ROOM_BYTES,
    MAX_ROOMS,
    MAX_TOTAL_BYTES,
    ROOM_MAX_AGE_SECONDS,
    Storage,
    StorageFullError,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"

# CSP совместим с локальной статикой, CodeMirror и WASM Loro:
# скрипты и стили только со своего origin, 'wasm-unsafe-eval' для WebAssembly,
# 'unsafe-inline' для стилей CodeMirror, ws/wss для поллинга и WebSocket.
SECURITY_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self' ws: wss:; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


class SecurityHeadersMiddleware:
    """Защитные HTTP-заголовки; HSTS только для HTTPS (локальный HTTP не ломается)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_security_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "same-origin"
                headers["Content-Security-Policy"] = SECURITY_CSP
                if api.is_production() or api._is_https(Request(scope)):
                    headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


CLEANUP_INTERVAL_SECONDS = 60 * 60
logger = logging.getLogger(__name__)


async def _cleanup_loop(app):
    # retention соблюдается и в долгоживущем процессе, а не только при старте;
    # сканирование и удаление выполняются в потоке, не блокируя event loop
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(app.state.storage.cleanup_old_rooms, ROOM_MAX_AGE_SECONDS)
        except Exception:
            logger.exception("Periodic room cleanup failed")


@asynccontextmanager
async def app_lifespan(app):
    await asyncio.to_thread(app.state.storage.cleanup_old_rooms, ROOM_MAX_AGE_SECONDS)
    cleanup_task = asyncio.create_task(_cleanup_loop(app))
    try:
        yield
    finally:
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass
        app.state.storage.close()
        close_sessions = getattr(app.state.sessions, "close", None)
        if close_sessions is not None:
            close_sessions()
        app.state.github.close()


def create_app(db_path=None, github=None, max_room_bytes=MAX_ROOM_BYTES):
    if db_path is None:
        db_path = os.environ.get("ROOMS_DB_PATH") or str(BASE_DIR / "data" / "rooms.db")

    # публичный идентификатор зарегистрированного приложения не секрет:
    # существующий деплой Fly работает с одним лишь GITHUB_CLIENT_SECRET
    client_id = os.environ.get("GITHUB_CLIENT_ID") or DEFAULT_CLIENT_ID
    # fail-fast: продакшен не стартует с заведомо нерабочей конфигурацией входа;
    # новых обязательных переменных нет — GITHUB_CLIENT_ID опционален
    if (
        github is None
        and api.is_production()
        and (not os.environ.get("GITHUB_CLIENT_SECRET") or not client_id)
    ):
        raise RuntimeError(
            "SYNC_ENV=production требует GITHUB_CLIENT_SECRET "
            "(GITHUB_CLIENT_ID опционален: по умолчанию публичный DEFAULT_CLIENT_ID)"
        )

    app = FastAPI(title="Loro Collaborative Editor", lifespan=app_lifespan)
    app.add_middleware(SecurityHeadersMiddleware)
    app.state.storage = Storage(
        db_path,
        max_room_bytes=max_room_bytes,
        max_total_bytes=int(os.environ.get("ROOMS_MAX_TOTAL_BYTES") or MAX_TOTAL_BYTES),
        max_rooms=int(os.environ.get("ROOMS_MAX_COUNT") or MAX_ROOMS),
    )
    app.state.rooms = RoomRegistry()
    app.state.presence = PresenceStore()
    app.state.poll = PollHub()
    app.state.github = github or GitHubClient(
        client_id=client_id,
        client_secret=os.environ.get("GITHUB_CLIENT_SECRET", ""),
    )
    # идентичность сессии переживает рестарт; OAuth-токены остаются только в памяти
    app.state.sessions = SessionStore(SESSION_TTL_SECONDS, MAX_SESSIONS, db_path=db_path)
    app.state.oauth_states = TTLStore(OAUTH_STATE_TTL_SECONDS, MAX_OAUTH_STATES)
    app.state.room_limiter = RateLimiter(ROOM_CREATE_MAX, ROOM_CREATE_WINDOW_SECONDS)

    @app.exception_handler(StorageFullError)
    async def storage_full_handler(request, exc):
        return JSONResponse(status_code=507, content={"detail": str(exc)})

    app.include_router(api.router)
    app.include_router(ws.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    async def index_page(request: Request):
        if request.app.state.sessions.get(request.cookies.get(api.SESSION_COOKIE)) is None:
            return RedirectResponse("/api/github/login", status_code=302)
        return FileResponse(INDEX_FILE)

    @app.get("/room/{room_id}")
    async def room_page(request: Request, room_id: str):
        if request.app.state.sessions.get(request.cookies.get(api.SESSION_COOKIE)) is None:
            return RedirectResponse(
                f"/api/github/login?room={quote(room_id, safe='')}", status_code=302
            )
        return FileResponse(INDEX_FILE)

    return app


app = create_app()
