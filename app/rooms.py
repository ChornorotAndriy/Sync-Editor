import asyncio
import json
import logging
import os
from collections import deque

from starlette.websockets import WebSocketDisconnect

# медленный получатель не держит комнату дольше этого времени: сбойный/зависший
# сокет исключается и закрывается, клиент догрузит историю после переподключения
WS_SEND_TIMEOUT_SECONDS = 10.0
BATCH_WINDOW = 0.025 if os.getenv("SYNC_WS_BATCH", "1") != "0" else 0.0
BATCH_LIMIT = 32
BATCH_BYTES = 64 * 1024
QUEUE_LIMIT = 64
QUEUE_BYTES = 1024 * 1024

logger = logging.getLogger(__name__)


def encode(message):
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False)


class _RoomBatch:
    def __init__(self, generation):
        self.generation = generation
        self.prefix = '{"type":"updates","generation":' + encode(generation) + ',"updates":['
        self.recent: deque[float] = deque(maxlen=12)
        self.entries: list[tuple[str, str | None, str | None]] = []
        self.size = 0
        self.timer: asyncio.TimerHandle | None = None

    def busy(self, now):
        self.recent.append(now)
        return len(self.recent) == 12 and now - self.recent[0] < 0.19

    def take(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        items, self.entries = self.entries, []
        self.size = 0
        return items


class _ClientChannel:
    """Персональная FIFO-очередь клиента с единственным отправителем.

    Порядок seq гарантируется очередью даже при параллельных рассылках,
    а медленный сокет задерживает только свою очередь, не остальных клиентов.
    """

    def __init__(self, ws):
        self.ws = ws
        self.queue: asyncio.Queue[tuple[str, int, asyncio.Future[bool] | None]] = asyncio.Queue()
        self.bytes = 0
        self.count = 0
        self.task = None
        self.current = None

    def abort(self):
        # все ожидающие доставки завершаем неуспехом: рассылка не должна
        # зависнуть на клиенте, который отключился/исключён
        if self.current is not None and not self.current.done():
            self.current.set_result(False)
        self.current = None
        while not self.queue.empty():
            _, size, future = self.queue.get_nowait()
            self.count -= 1
            self.bytes -= size
            if future is not None and not future.done():
                future.set_result(False)

    def cancel(self):
        self.abort()
        task = self.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()


class RoomRegistry:
    def __init__(self):
        self._rooms = {}
        self._broadcast_locks = {}
        self._channels = {}
        self._batches: dict[str, _RoomBatch] = {}
        self._closing: set[asyncio.Task[None]] = set()

    def add_client(self, room_id, client_id, websocket, user, *, batches=False, generation=None):
        previous = self._rooms.get(room_id, {}).get(client_id)
        if previous is not None and previous["ws"] is websocket:
            previous["user"] = user
            return
        self._flush(room_id)
        if previous is not None:
            # реконнект того же clientId: очередь старого сокета не нужна,
            # новый клиент догрузит историю от своего lastSeq
            self._drop_channel(room_id, client_id, previous["ws"])
        self._rooms.setdefault(room_id, {})[client_id] = {
            "ws": websocket,
            "user": user,
            "batches": batches,
            "generation": generation,
        }

    def _drop_channel(self, room_id, client_id, websocket=None):
        key = (room_id, client_id)
        channel = self._channels.get(key)
        if channel is None:
            return
        if websocket is not None and channel.ws is not websocket:
            return
        del self._channels[key]
        channel.cancel()

    def remove_client(self, room_id, client_id, websocket=None):
        """Удалить регистрацию; с websocket — только если это тот же сокет.

        Защита от гонки реконнекта: запоздавший cleanup старого соединения
        не должен удалять регистрацию нового сокета того же клиента.
        """
        room = self._rooms.get(room_id)
        if room is None:
            return False
        info = room.get(client_id)
        if info is None:
            return False
        if websocket is not None and info["ws"] is not websocket:
            return False
        del room[client_id]
        if not room:
            del self._rooms[room_id]
            batch = self._batches.pop(room_id, None)
            if batch is not None:
                batch.take()
        self._drop_channel(room_id, client_id, websocket)
        return True

    def get_clients(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return {}
        return dict(room)

    def is_current(self, room_id, client_id, ws):
        info = self._rooms.get(room_id, {}).get(client_id)
        return info is not None and info["ws"] is ws

    def clients_count(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return 0
        return len(room)

    def lock_for(self, room_id):
        """Замок комнаты: позволяет выполнить append и рассылку атомарно по порядку seq."""
        return self._broadcast_locks.setdefault(room_id, asyncio.Lock())

    def cleanup_lock(self, room_id):
        lock = self._broadcast_locks.get(room_id)
        if lock is not None and not lock.locked() and room_id not in self._rooms:
            self._broadcast_locks.pop(room_id, None)

    async def _send_loop(self, room_id, client_id, channel):
        try:
            while True:
                payload, size, future = await channel.queue.get()
                if future is not None and future.done():
                    channel.bytes -= size
                    channel.count -= 1
                    continue
                channel.current = future
                try:
                    async with asyncio.timeout(WS_SEND_TIMEOUT_SECONDS):
                        if hasattr(channel.ws, "send_text"):
                            await channel.ws.send_text(payload)
                        else:
                            await channel.ws.send_json(json.loads(payload))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # сбойный/медленный сокет исключаем и закрываем: клиент
                    # переподключится и догрузит историю от своего lastSeq
                    # вместо тихой потери апдейта. Future завершаем только
                    # после close, чтобы рассылка не вернулась раньше закрытия.
                    if isinstance(exc, (WebSocketDisconnect, TimeoutError, OSError, RuntimeError)):
                        logger.debug(
                            "Send to client %s in room %s failed (%s)",
                            client_id,
                            room_id,
                            type(exc).__name__,
                        )
                    else:
                        logger.exception("Unexpected send failure in room %s", room_id)
                    channel.current = None
                    self.remove_client(room_id, client_id, channel.ws)
                    try:
                        await asyncio.wait_for(channel.ws.close(code=1011), WS_SEND_TIMEOUT_SECONDS)
                    except Exception as close_exc:
                        if isinstance(
                            close_exc, (WebSocketDisconnect, TimeoutError, OSError, RuntimeError)
                        ):
                            logger.debug(
                                "Close after send failure in room %s failed (%s)",
                                room_id,
                                type(close_exc).__name__,
                            )
                        else:
                            logger.exception("Unexpected close failure in room %s", room_id)
                    if future is not None and not future.done():
                        future.set_result(False)
                    return
                else:
                    if future is not None and not future.done():
                        future.set_result(True)
                finally:
                    channel.bytes -= size
                    channel.count -= 1
                    channel.current = None
        except asyncio.CancelledError:
            pass

    async def _disconnect(self, ws):
        try:
            async with asyncio.timeout(WS_SEND_TIMEOUT_SECONDS):
                await ws.close(code=1011)
        except (WebSocketDisconnect, OSError, RuntimeError, TimeoutError):
            pass

    def _put(self, room_id, client_id, info, payload, future=None):
        channel = self._channel_for(room_id, client_id, info)
        size = len(payload) if payload.isascii() else len(payload.encode())
        if channel.count >= QUEUE_LIMIT or channel.bytes + size > QUEUE_BYTES:
            self.remove_client(room_id, client_id, channel.ws)
            task = asyncio.create_task(self._disconnect(channel.ws))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)
            if future is not None:
                future.set_result(False)
            return
        channel.count += 1
        channel.bytes += size
        channel.queue.put_nowait((payload, size, future))

    def publish(self, room_id, generation, message, author=None, ack=None):
        room = self._rooms.get(room_id)
        if not room:
            return
        batch = self._batches.get(room_id)
        if batch is None or batch.generation != generation:
            if batch is not None:
                batch.take()
            batch = self._batches[room_id] = _RoomBatch(generation)
        body = encode(message)
        short = encode(ack) if author is not None else None
        size = len(body.encode()) + 1
        if batch.size + size + len(batch.prefix) + 2 > BATCH_BYTES:
            self._flush(room_id)
        batch.entries.append((body, author, short))
        batch.size += size
        loop = asyncio.get_running_loop()
        busy = batch.busy(loop.time())
        if (
            not BATCH_WINDOW
            or len(batch.entries) >= BATCH_LIMIT
            or batch.size + len(batch.prefix) + 2 >= BATCH_BYTES
        ):
            self._flush(room_id)
        elif batch.timer is None:
            if busy and any(info["batches"] for info in room.values()):
                batch.timer = loop.call_later(BATCH_WINDOW, self._flush, room_id)
            else:
                self._flush(room_id)

    def _flush(self, room_id):
        batch = self._batches.get(room_id)
        if batch is None or not batch.entries:
            return
        entries = batch.take()
        combined = None
        authors = {author for _, author, _ in entries if author is not None}
        for client_id, info in self.get_clients(room_id).items():
            if info["generation"] is not None and info["generation"] != batch.generation:
                continue
            if not info["batches"] or len(entries) == 1:
                for body, author, short in entries:
                    if self._rooms.get(room_id, {}).get(client_id) is not info:
                        break
                    self._put(room_id, client_id, info, short if author == client_id else body)
            elif client_id in authors:
                parts = [short if author == client_id else body for body, author, short in entries]
                self._put(room_id, client_id, info, batch.prefix + ",".join(parts) + "]}")
            else:
                if combined is None:
                    combined = batch.prefix + ",".join(body for body, _, _ in entries) + "]}"
                self._put(room_id, client_id, info, combined)

    def _enqueue(self, room_id, message, exclude_client_id, exclude_ack):
        """Разложить сообщение по персональным очередям (без ожидания сети).

        exclude_ack — облегчённое подтверждение автору вместо полного эха:
        тот же тип/seq, но без тела апдейта (клиент уже применил его локально).
        """
        pending = []
        message = encode(message)
        for client_id, info in self.get_clients(room_id).items():
            payload = message
            if exclude_client_id is not None and client_id == exclude_client_id:
                if exclude_ack is None:
                    continue
                payload = encode(exclude_ack)
            future = asyncio.get_running_loop().create_future()
            self._put(room_id, client_id, info, payload, future)
            pending.append(future)
        return pending

    def _channel_for(self, room_id, client_id, info):
        key = (room_id, client_id)
        channel = self._channels.get(key)
        if channel is None or channel.ws is not info["ws"]:
            if channel is not None:
                self._drop_channel(room_id, client_id, channel.ws)
            channel = _ClientChannel(info["ws"])
            self._channels[key] = channel
            channel.task = asyncio.create_task(self._send_loop(room_id, client_id, channel))
        return channel

    def confirm(self, room_id, client_id, payload):
        self._flush(room_id)
        info = self._rooms.get(room_id, {}).get(client_id)
        if info is not None:
            self._put(room_id, client_id, info, encode(payload))

    async def broadcast_locked(self, room_id, message, exclude_client_id=None, exclude_ack=None):
        """Рассылка с уже удерживаемым замком комнаты (порядок seq сохраняется).

        Постановка в персональные FIFO-очереди выполняется под замком вызывающего —
        этим фиксируется порядок seq. Ожидание доставок идёт с временно отпущенным
        замком: медленный сокет не блокирует следующие append/рассылки комнаты,
        а порядок у каждого получателя гарантирует его очередь. Перед возвратом
        замок захватывается снова, чтобы `async with` вызывающего остался
        корректным. Ожидание всех доставок сохранено: это обратное давление
        (очередь не растёт безгранично при замедлении клиента) и контракт
        синхронной доставки — сбойные сокеты к моменту возврата исключены.
        """
        lock = self.lock_for(room_id)
        pending = self._enqueue(room_id, message, exclude_client_id, exclude_ack)
        if not pending:
            return
        held = lock.locked()
        if held:
            lock.release()
        try:
            await asyncio.gather(*pending)
        finally:
            if held:
                # возвращаем замок вызывающему даже при отмене; повторно не
                # берём lock_for: за время ожидания запись могла быть очищена
                await lock.acquire()

    async def broadcast(self, room_id, message, exclude_client_id=None, exclude_ack=None):
        # порядок seq фиксируется постановкой в очереди под замком комнаты;
        # сами отправки идут параллельно в персональных отправителях
        lock = self.lock_for(room_id)
        async with lock:
            pending = self._enqueue(room_id, message, exclude_client_id, exclude_ack)
        # ожидание доставок вне замка: медленный сокет не держит следующие
        # append/рассылки комнаты (порядок гарантирует FIFO-очередь клиента)
        if pending:
            await asyncio.gather(*pending)
        self.cleanup_lock(room_id)
