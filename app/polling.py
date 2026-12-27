import asyncio


class PollHub:
    def __init__(self):
        # room_id -> {event: after}: будим только тех, кто ещё не получил seq
        self._waiters = {}

    def notify(self, room_id, seq=None):
        waiters = self._waiters.get(room_id)
        if waiters is None:
            return
        for event, after in list(waiters.items()):
            if seq is None or after < seq:
                event.set()

    async def wait_updates(self, storage, room_id, after, timeout, limit):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while True:
            event = asyncio.Event()
            waiters = self._waiters.setdefault(room_id, {})
            waiters[event] = after
            try:
                updates = await asyncio.to_thread(storage.get_updates_since, room_id, after, limit)
                if updates:
                    return updates
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return []
                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining)
                except TimeoutError:
                    return []
            finally:
                waiters = self._waiters.get(room_id)
                if waiters is not None:
                    waiters.pop(event, None)
                    if not waiters:
                        del self._waiters[room_id]
