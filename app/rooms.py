import asyncio
import logging

from starlette.websockets import WebSocketDisconnect

# медленный получатель не держит комнату дольше этого времени: сбойный/зависший
# сокет исключается и закрывается, клиент догрузит историю после переподключения
WS_SEND_TIMEOUT_SECONDS = 10.0

logger = logging.getLogger(__name__)


class _ClientChannel:
    """Персональная FIFO-очередь клиента с единственным отправителем.

    Порядок seq гарантируется очередью даже при параллельных рассылках,
    а медленный сокет задерживает только свою очередь, не остальных клиентов.
    """

    def __init__(self, ws):
        self.ws = ws
        self.queue: asyncio.Queue[tuple[dict[str, object], asyncio.Future[bool]]] = asyncio.Queue()
        self.task = None
        self.current = None

    def abort(self):
        # все ожидающие доставки завершаем неуспехом: рассылка не должна
        # зависнуть на клиенте, который отключился/исключён
        if self.current is not None and not self.current.done():
            self.current.set_result(False)
        self.current = None
        while not self.queue.empty():
            _, future = self.queue.get_nowait()
            if not future.done():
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

    def add_client(self, room_id, client_id, websocket, user):
        room = self._rooms.setdefault(room_id, {})
        previous = room.get(client_id)
        if previous is not None and previous["ws"] is not websocket:
            # реконнект того же clientId: очередь старого сокета не нужна,
            # новый клиент догрузит историю от своего lastSeq
            self._drop_channel(room_id, client_id, previous["ws"])
        room[client_id] = {"ws": websocket, "user": user}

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
        self._drop_channel(room_id, client_id, websocket)
        return True

    def get_clients(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return {}
        return dict(room)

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
                payload, future = await channel.queue.get()
                if future.done():
                    continue
                channel.current = future
                try:
                    await asyncio.wait_for(channel.ws.send_json(payload), WS_SEND_TIMEOUT_SECONDS)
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
                    if not future.done():
                        future.set_result(False)
                    return
                else:
                    if not future.done():
                        future.set_result(True)
                finally:
                    channel.current = None
        except asyncio.CancelledError:
            pass

    def _enqueue(self, room_id, message, exclude_client_id, exclude_ack):
        """Разложить сообщение по персональным очередям (без ожидания сети).

        exclude_ack — облегчённое подтверждение автору вместо полного эха:
        тот же тип/seq, но без тела апдейта (клиент уже применил его локально).
        """
        pending = []
        for client_id, info in self.get_clients(room_id).items():
            payload = message
            if exclude_client_id is not None and client_id == exclude_client_id:
                if exclude_ack is None:
                    continue
                payload = exclude_ack
            channel = self._channel_for(room_id, client_id, info)
            future = asyncio.get_running_loop().create_future()
            channel.queue.put_nowait((payload, future))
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

    async def send_to_client_locked(self, room_id, client_id, payload):
        lock = self.lock_for(room_id)
        info = self._rooms.get(room_id, {}).get(client_id)
        if info is None:
            return False
        channel = self._channel_for(room_id, client_id, info)
        future = asyncio.get_running_loop().create_future()
        channel.queue.put_nowait((payload, future))
        held = lock.locked()
        if held:
            lock.release()
        try:
            return await future
        finally:
            if held:
                await lock.acquire()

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
