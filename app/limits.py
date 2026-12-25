import time

ROOM_CREATE_MAX = 5
ROOM_CREATE_WINDOW_SECONDS = 60 * 60


class RateLimiter:
    def __init__(self, max_events, window_seconds, max_keys=10000):
        self._max_events = max_events
        self._window = window_seconds
        self._max_keys = max_keys
        self._events = {}

    def allow(self, key):
        now = time.monotonic()
        events = self._events.setdefault(key, [])
        cutoff = now - self._window
        while events and events[0] <= cutoff:
            events.pop(0)
        if len(events) >= self._max_events:
            return False
        events.append(now)
        self._evict(now)
        return True

    def _evict(self, now):
        if len(self._events) <= self._max_keys:
            return
        cutoff = now - self._window
        for key in list(self._events):
            events = self._events[key]
            if not events or events[-1] <= cutoff:
                del self._events[key]
        while len(self._events) > self._max_keys:
            del self._events[next(iter(self._events))]
