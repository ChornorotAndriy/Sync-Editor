import time

SESSION_TTL_SECONDS = 12 * 60 * 60
OAUTH_STATE_TTL_SECONDS = 600
MAX_SESSIONS = 1000
MAX_OAUTH_STATES = 1000


class TTLStore:
    def __init__(self, ttl_seconds, max_items):
        self._ttl = ttl_seconds
        self._max_items = max_items
        self._items = {}

    def put(self, key, value=None):
        self._purge()
        while len(self._items) >= self._max_items:
            del self._items[next(iter(self._items))]
        self._items[key] = (value, time.monotonic() + self._ttl)

    def get(self, key):
        if key not in self:
            return None
        return self._items[key][0]

    def pop(self, key):
        value = self.get(key)
        self._items.pop(key, None)
        return value

    def __contains__(self, key):
        item = self._items.get(key)
        if item is None:
            return False
        if time.monotonic() > item[1]:
            del self._items[key]
            return False
        return True

    def _purge(self):
        now = time.monotonic()
        for key in [key for key, item in self._items.items() if now > item[1]]:
            del self._items[key]
