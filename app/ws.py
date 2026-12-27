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
from .rooms import BATCH_BYTES, BATCH_LIMIT, BATCH_WINDOW, WS_SEND_TIMEOUT_SECONDS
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


def _submitted(message):
    entries = message.get("updates")
    if not isinstance(entries, list) or not 1 <= len(entries) <= BATCH_LIMIT:
        return None
    if len(json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode()) > BATCH_BYTES:
        return None
    items = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        key = entry.get("updateId")
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or key in seen:
            return None
        if not valid_update(entry.get("update")):
            return None
        items.append((key, entry["update"]))
        seen.add(key)
    return items


async def _save(state, room_id, generation, client_id, author, ack_only, entries, legacy):
    async with state.rooms.lock_for(room_id):
        if len(entries) == 1 and entries[0][0] is None and legacy:
            seq = await asyncio.to_thread(state.storage.append_update, room_id, entries[0][1])
            results = [(seq, True)]
        else:
            results = await asyncio.to_thread(
                state.storage.append_many, room_id, entries, author, generation
            )
        for (update_id, data), (seq, inserted) in zip(entries, results, strict=True):
            ack = {"type": "update", "clientId": client_id, "seq": seq}
            if update_id is not None:
                ack["updateId"] = update_id
            if not inserted:
                state.rooms.confirm(room_id, client_id, ack)
                continue
            state.poll.notify(room_id, seq)
            state.rooms.publish(
                room_id,
                generation,
                {**ack, "update": data},
                client_id if ack_only else None,
                ack if ack_only else None,
            )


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
    current_generation = await asyncio.to_thread(state.storage.room_generation, room_id)
    if client_generation is not None and current_generation != client_generation:
        await websocket.close(code=4009, reason="устаревшее поколение комнаты")
        return
    batches = hello.get("receiveBatchV1") is True and BATCH_WINDOW > 0
    previous = state.rooms.get_clients(room_id).get(client_id)
    state.rooms.add_client(
        room_id, client_id, websocket, user, batches=batches, generation=current_generation
    )
    state.presence.update(room_id, client_id, user)
    await asyncio.to_thread(state.storage.touch_room, room_id)

    try:
        while True:
            updates = await asyncio.to_thread(
                state.storage.get_updates_since, room_id, last_seq, HISTORY_DEFAULT_LIMIT
            )
            history = {"type": "history", "updates": updates}
            if batches:
                history["acceptBatchV1"] = True
            await websocket.send_json(history)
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
            if not state.rooms.is_current(room_id, client_id, websocket):
                return
            message_type = message.get("type")

            if message_type in ("update", "submitBatch"):
                if message_type == "submitBatch":
                    entries = _submitted(message) if batches else None
                    if not entries:
                        await websocket.close(code=1008, reason="некорректный пакет")
                        return
                else:
                    update = message.get("update")
                    if not valid_update(update):
                        continue
                    update_id = message.get("updateId")
                    if not isinstance(update_id, str) or not 1 <= len(update_id) <= 128:
                        update_id = None
                    entries = [(update_id, update)]
                try:
                    await _save(
                        state, room_id, current_generation, client_id, author_key, ack_only, entries,
                        client_generation is None and not batches,
                    )
                except StorageFullError:
                    await websocket.close(code=1008, reason="хранилище переполнено")
                    return
                except GenerationMismatchError:
                    await websocket.close(code=4009, reason="устаревшее поколение комнаты")
                    return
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
