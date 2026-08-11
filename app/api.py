from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api")

POLL_TIMEOUT_MAX_SECONDS = 55.0


class RoomCreate(BaseModel):
    roomId: str | None = None


class UserBody(BaseModel):
    name: str
    color: str


class PresenceBody(BaseModel):
    clientId: str
    user: UserBody


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.post("/rooms")
async def create_room(request: Request, body: RoomCreate | None = None):
    requested_id = body.roomId if body is not None else None
    room = request.app.state.storage.create_room(requested_id)
    return room


@router.get("/rooms/{room_id}")
async def get_room(request: Request, room_id: str):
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
):
    storage = request.app.state.storage
    storage.ensure_room(room_id)
    updates = storage.get_updates_since(room_id, after)
    return {"updates": updates, "lastSeq": storage.last_seq(room_id)}


@router.get("/rooms/{room_id}/presence")
async def get_presence(request: Request, room_id: str):
    users = request.app.state.presence.get_users(room_id)
    return {"users": users}


@router.post("/rooms/{room_id}/presence")
async def post_presence(request: Request, room_id: str, body: PresenceBody):
    state = request.app.state
    state.presence.update(room_id, body.clientId, body.user.model_dump())
    return {"ok": True}


@router.get("/rooms/{room_id}/poll")
async def poll(
    request: Request,
    room_id: str,
    after: int = Query(0, ge=0),
    timeout: float = Query(25.0, ge=1.0, le=POLL_TIMEOUT_MAX_SECONDS),
):
    state = request.app.state
    updates = await state.poll.wait_updates(state.storage, room_id, after, timeout)
    return {"after": after, "updates": updates}
