import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import api, ws
from .github import DEFAULT_CLIENT_ID, GitHubClient
from .polling import PollHub
from .presence import PresenceStore
from .rooms import RoomRegistry
from .storage import Storage

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"


@asynccontextmanager
async def app_lifespan(app):
    yield
    app.state.storage.close()
    app.state.github.close()


def create_app(db_path=None, github=None):
    if db_path is None:
        db_path = os.environ.get("ROOMS_DB_PATH") or str(BASE_DIR / "data" / "rooms.db")

    app = FastAPI(title="Loro Collaborative Editor", lifespan=app_lifespan)
    app.state.storage = Storage(db_path)
    app.state.rooms = RoomRegistry()
    app.state.presence = PresenceStore()
    app.state.poll = PollHub()
    app.state.github = github or GitHubClient(
        client_id=os.environ.get("GITHUB_CLIENT_ID") or DEFAULT_CLIENT_ID,
        client_secret=os.environ.get("GITHUB_CLIENT_SECRET", ""),
    )
    app.state.sessions = {}
    app.state.oauth_states = set()

    app.include_router(api.router)
    app.include_router(ws.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    async def index_page():
        return FileResponse(INDEX_FILE)

    @app.get("/room/{room_id}")
    async def room_page(room_id: str):
        return FileResponse(INDEX_FILE)

    return app


app = create_app()
