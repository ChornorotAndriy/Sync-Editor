import asyncio
import logging

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from .api import HISTORY_DEFAULT_LIMIT, SESSION_COOKIE, client_ip, display_name, valid_update

router = APIRouter()

HELLO_TIMEOUT_SECONDS = 10.0
logger = logging.getLogger(__name__)


async def broadcast_presence_list(state, room_id):
    users = state.presence.get_users(room_id)
    await state.rooms.broadcast(room_id, {"type": "presence-list", "users": users})


@router.websocket("/ws/{room_id}")
async def ws_endpoint(websocket: WebSocket, room_id: str):
    await websocket.accept()
    state = websocket.app.state

    try:
        hello = await asyncio.wait_for(websocket.receive_json(), HELLO_TIMEOUT_SECONDS)
    except Exception:
        await websocket.close(code=1002)
        return

    if not isinstance(hello, dict) or hello.get("type") != "hello" or not hello.get("clientId"):
        await websocket.close(code=1002)
        return

    session = state.sessions.get(websocket.cookies.get(SESSION_COOKIE))
    if session is None:
        await websocket.close(code=1008, reason="нужен вход через GitHub")
        return

    client_id = str(hello["clientId"])
    user = hello.get("user") or {}
    if isinstance(user, dict):
        user["name"] = display_name(session, user.get("name"))
    try:
        last_seq = int(hello.get("lastSeq") or 0)
    except (TypeError, ValueError):
        last_seq = 0

    if not state.storage.room_exists(room_id) and not state.room_limiter.allow(client_ip(websocket)):
        await websocket.close(code=1008, reason="слишком много новых комнат")
        return

    state.storage.ensure_room(room_id)
    state.rooms.add_client(room_id, client_id, websocket, user)
    state.presence.update(room_id, client_id, user)

    try:
        while True:
            updates = state.storage.get_updates_since(room_id, last_seq, HISTORY_DEFAULT_LIMIT)
            await websocket.send_json({"type": "history", "updates": updates})
            if len(updates) < HISTORY_DEFAULT_LIMIT:
                break
            last_seq = updates[-1]["seq"]
        await broadcast_presence_list(state, room_id)

        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            message_type = message.get("type")

            if message_type == "update":
                update = message.get("update")
                if not valid_update(update):
                    continue
                if state.storage.room_bytes(room_id) + len(update) > state.storage.max_room_bytes:
                    await websocket.close(code=1008, reason="комната переполнена")
                    return
                seq = state.storage.append_update(room_id, update)
                state.poll.notify(room_id)
                await state.rooms.broadcast(
                    room_id,
                    {
                        "type": "update",
                        "clientId": client_id,
                        "seq": seq,
                        "update": update,
                    },
                )
            elif message_type == "presence":
                user = message.get("user")
                if not isinstance(user, dict):
                    continue
                user["name"] = display_name(session, user.get("name"))
                state.presence.update(room_id, client_id, user)
                state.rooms.add_client(room_id, client_id, websocket, user)
                await broadcast_presence_list(state, room_id)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Unexpected WebSocket error in room %s", room_id)
    finally:
        state.rooms.remove_client(room_id, client_id)
        state.presence.remove(room_id, client_id)
        await broadcast_presence_list(state, room_id)
