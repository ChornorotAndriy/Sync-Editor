import asyncio
import json
import logging
import os
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from .api import (
    HISTORY_DEFAULT_LIMIT,
    SESSION_COOKIE,
    client_ip,
    display_name,
    valid_update,
)
from .rooms import WS_SEND_TIMEOUT_SECONDS
from .storage import GenerationMismatchError, StorageFullError

router = APIRouter()

HELLO_TIMEOUT_SECONDS = 10.0
logger = logging.getLogger(__name__)


def _origin_allowed(websocket: WebSocket) -> bool:
    """Проверка Origin для WS с cookie-аутентификацией.

    Без заголовка Origin (не-браузерные клиенты) соединение допускается;
    браузерный Origin должен совпадать с хостом приложения или входить
    в явный список ALLOWED_ORIGINS.
    """
    origin = websocket.headers.get("origin", "").strip()
    if not origin:
        return True
    allowed = {
        item.strip().rstrip("/")
        for item in os.environ.get("ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    }
    if origin.rstrip("/") in allowed:
        return True
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    origin_host = parts.netloc.lower()
    if parts.scheme == "http" and origin_host.endswith(":80"):
        origin_host = origin_host[:-3]
    elif parts.scheme == "https" and origin_host.endswith(":443"):
        origin_host = origin_host[:-4]
    host = (websocket.headers.get("host") or websocket.url.netloc).lower()
    return origin_host == host


async def broadcast_presence_list(state, room_id, force=False):
    """Рассылка списка участников; при неизменном составе heartbeat не рассылается.

    force=True для входа/выхода участника: новый сокет должен получить список,
    даже если состав комнаты формально не изменился (реконнект того же клиента).
    """
    users = state.presence.get_users(room_id)
    signature = json.dumps(users, sort_keys=True, ensure_ascii=False)
    cache = getattr(state, "_presence_signatures", None)
    if cache is None:
        cache = {}
        state._presence_signatures = cache
    if not force and cache.get(room_id) == signature:
        return
    cache[room_id] = signature
    await state.rooms.broadcast(room_id, {"type": "presence-list", "users": users})


@router.websocket("/ws/{room_id}")
async def ws_endpoint(websocket: WebSocket, room_id: str):
    if not _origin_allowed(websocket):
        await websocket.close(code=1008, reason="недопустимый Origin")
        return
    await websocket.accept()
    state = websocket.app.state

    try:
        hello = await asyncio.wait_for(websocket.receive_json(), HELLO_TIMEOUT_SECONDS)
    except Exception as exc:
        if isinstance(
            exc, (WebSocketDisconnect, TimeoutError, OSError, RuntimeError, ValueError, KeyError)
        ):
            logger.debug("Hello receive failed in room %s (%s)", room_id, type(exc).__name__)
        else:
            logger.exception("Unexpected hello receive failure in room %s", room_id)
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
    author_key = f"user:{session['login']}"
    user = hello.get("user") or {}
    if isinstance(user, dict):
        user["name"] = display_name(session, user.get("name"))
    # новый клиент просит подтверждение без эха тела апдейта; старые клиенты
    # (без флага) по-прежнему получают полное эхо — совместимость сохранена
    ack_only = hello.get("ackOnly") is True
    client_generation = hello.get("generation")
    if not isinstance(client_generation, str) or not client_generation:
        client_generation = None
    try:
        last_seq = int(hello.get("lastSeq") or 0)
    except (TypeError, ValueError):
        last_seq = 0

    room_exists = await asyncio.to_thread(state.storage.room_exists, room_id)
    if not room_exists and not state.room_limiter.allow(client_ip(websocket)):
        await websocket.close(code=1008, reason="слишком много новых комнат")
        return

    try:
        await asyncio.to_thread(state.storage.ensure_room, room_id)
    except StorageFullError:
        await websocket.close(code=1008, reason="хранилище переполнено")
        return
    if client_generation is not None:
        current_generation = await asyncio.to_thread(state.storage.room_generation, room_id)
        if current_generation != client_generation:
            await websocket.close(code=4009, reason="устаревшее поколение комнаты")
            return
    previous = state.rooms.get_clients(room_id).get(client_id)
    state.rooms.add_client(room_id, client_id, websocket, user)
    state.presence.update(room_id, client_id, user)
    await asyncio.to_thread(state.storage.touch_room, room_id)

    try:
        while True:
            updates = await asyncio.to_thread(
                state.storage.get_updates_since, room_id, last_seq, HISTORY_DEFAULT_LIMIT
            )
            await websocket.send_json({"type": "history", "updates": updates})
            if len(updates) < HISTORY_DEFAULT_LIMIT:
                break
            last_seq = updates[-1]["seq"]
        await broadcast_presence_list(state, room_id, force=True)
        if previous is not None and previous["ws"] is not websocket:
            # прежний сокет того же клиента ещё открыт (полуоткрытый разрыв):
            # он больше не в реестре рассылки, но должен увидеть новое присутствие
            # (force-рассылка доходит только до нового сокета). Таймаут отправки —
            # как у обычной рассылки: зависший сокет не держит новое соединение.
            try:
                await asyncio.wait_for(
                    previous["ws"].send_json(
                        {"type": "presence-list", "users": state.presence.get_users(room_id)}
                    ),
                    WS_SEND_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                if isinstance(exc, (WebSocketDisconnect, TimeoutError, OSError, RuntimeError)):
                    logger.debug(
                        "Presence send to previous socket in room %s failed (%s)",
                        room_id,
                        type(exc).__name__,
                    )
                else:
                    logger.exception("Unexpected presence send failure in room %s", room_id)

        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            message_type = message.get("type")

            if message_type == "update":
                update = message.get("update")
                if update is None or not valid_update(update):
                    continue
                update_id = message.get("updateId")
                if not isinstance(update_id, str) or not update_id or len(update_id) > 128:
                    update_id = None
                # append и рассылка под одним замком комнаты: вынос SQLite в
                # поток не должен менять порядок доставки seq получателям
                async with state.rooms.lock_for(room_id):
                    known_seq = None
                    if update_id is not None:
                        known = await asyncio.to_thread(
                            state.storage.find_client_update, room_id, author_key, update_id
                        )
                        if known is not None and known["update"] == update:
                            known_seq = known["seq"]
                    if known_seq is not None:
                        await state.rooms.send_to_client_locked(
                            room_id,
                            client_id,
                            {
                                "type": "update",
                                "clientId": client_id,
                                "seq": known_seq,
                                "updateId": update_id,
                            },
                        )
                    else:
                        room_bytes = await asyncio.to_thread(state.storage.room_bytes, room_id)
                        if room_bytes + len(update) > state.storage.max_room_bytes:
                            await websocket.close(code=1008, reason="комната переполнена")
                            return
                        try:
                            if update_id is None and client_generation is None:
                                seq = await asyncio.to_thread(
                                    state.storage.append_update, room_id, update
                                )
                            elif update_id is None:
                                seq = await asyncio.to_thread(
                                    state.storage.append_update,
                                    room_id,
                                    update,
                                    expected_generation=client_generation,
                                )
                            else:
                                seq = await asyncio.to_thread(
                                    state.storage.append_update,
                                    room_id,
                                    update,
                                    client_id=author_key,
                                    update_id=update_id,
                                    expected_generation=client_generation,
                                )
                        except StorageFullError:
                            await websocket.close(code=1008, reason="хранилище переполнено")
                            return
                        except GenerationMismatchError:
                            await websocket.close(code=4009, reason="устаревшее поколение комнаты")
                            return
                        state.poll.notify(room_id, seq)
                        full_message = {
                            "type": "update",
                            "clientId": client_id,
                            "seq": seq,
                            "update": update,
                        }
                        ack_message = {"type": "update", "clientId": client_id, "seq": seq}
                        if update_id is not None:
                            full_message["updateId"] = update_id
                            ack_message["updateId"] = update_id
                        await state.rooms.broadcast_locked(
                            room_id,
                            full_message,
                            exclude_client_id=client_id if ack_only else None,
                            exclude_ack=ack_message if ack_only else None,
                        )
                state.rooms.cleanup_lock(room_id)
            elif message_type == "presence":
                user = message.get("user")
                if not isinstance(user, dict):
                    continue
                user["name"] = display_name(session, user.get("name"))
                state.presence.update(room_id, client_id, user)
                state.rooms.add_client(room_id, client_id, websocket, user)
                # heartbeat с неизменным составом не вызывает рассылку всем
                await broadcast_presence_list(state, room_id)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Unexpected WebSocket error in room %s", room_id)
    finally:
        # удаляем только свою регистрацию: если клиент уже переподключился
        # (тот же clientId, новый сокет), присутствие нового соединения живо
        state.rooms.remove_client(room_id, client_id, websocket)
        if state.rooms.get_clients(room_id).get(client_id) is None:
            state.presence.remove(room_id, client_id)
            await broadcast_presence_list(state, room_id, force=True)
        if not state.rooms.clients_count(room_id):
            getattr(state, "_presence_signatures", {}).pop(room_id, None)
        state.rooms.cleanup_lock(room_id)
