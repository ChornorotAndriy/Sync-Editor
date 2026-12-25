import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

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
    TTLStore,
)
from .storage import MAX_ROOM_BYTES, ROOM_MAX_AGE_SECONDS, Storage

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"


@asynccontextmanager
async def app_lifespan(app):
    app.state.storage.cleanup_old_rooms(ROOM_MAX_AGE_SECONDS)
    yield
    app.state.storage.close()
    app.state.github.close()


def create_app(db_path=None, github=None, max_room_bytes=MAX_ROOM_BYTES):
    if db_path is None:
        db_path = os.environ.get("ROOMS_DB_PATH") or str(BASE_DIR / "data" / "rooms.db")

    app = FastAPI(title="Loro Collaborative Editor", lifespan=app_lifespan)
    app.state.storage = Storage(db_path, max_room_bytes=max_room_bytes)
    app.state.rooms = RoomRegistry()
    app.state.presence = PresenceStore()
    app.state.poll = PollHub()
    app.state.github = github or GitHubClient(
        client_id=os.environ.get("GITHUB_CLIENT_ID") or DEFAULT_CLIENT_ID,
        client_secret=os.environ.get("GITHUB_CLIENT_SECRET", ""),
    )
    app.state.sessions = TTLStore(SESSION_TTL_SECONDS, MAX_SESSIONS)
    app.state.oauth_states = TTLStore(OAUTH_STATE_TTL_SECONDS, MAX_OAUTH_STATES)
    app.state.room_limiter = RateLimiter(ROOM_CREATE_MAX, ROOM_CREATE_WINDOW_SECONDS)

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
