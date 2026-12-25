import asyncio


class PollHub:
    def __init__(self):
        self._waiters = {}

    def notify(self, room_id):
        waiters = self._waiters.get(room_id)
        if waiters is None:
            return
        for event in waiters:
            event.set()

    async def wait_updates(self, storage, room_id, after, timeout, limit):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while True:
            updates = storage.get_updates_since(room_id, after, limit)
            if updates:
                return updates
            remaining = deadline - loop.time()
            if remaining <= 0:
                return []
            event = asyncio.Event()
            self._waiters.setdefault(room_id, set()).add(event)
            try:
                await asyncio.wait_for(event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return []
            finally:
                waiters = self._waiters.get(room_id)
                if waiters is not None:
                    waiters.discard(event)
                    if not waiters:
                        del self._waiters[room_id]
