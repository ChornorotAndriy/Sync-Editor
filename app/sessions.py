import hashlib
import sqlite3
import threading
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


class SessionStore:
    """Сессии в памяти + персистентная идентичность на диске.

    В SQLite сохраняются только SHA-256 идентификатора сессии, login и срок
    действия; OAuth-токены никогда не пишутся на диск. После рестарта вход
    сохраняется для редактирования комнат, а операции GitHub (gist) требуют
    повторного входа. Интерфейс совместим с TTLStore (get/put/pop/__contains__).
    """

    def __init__(self, ttl_seconds, max_items, db_path=None):
        self._memory = TTLStore(ttl_seconds, max_items)
        self._ttl = ttl_seconds
        self._max_items = max_items
        self._lock = threading.Lock()
        self._db = None
        if db_path is not None:
            self._db = sqlite3.connect(str(db_path), check_same_thread=False)
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    key_hash TEXT PRIMARY KEY,
                    login TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            self._db.commit()

    @staticmethod
    def _key_hash(key):
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def put(self, key, value=None):
        self._memory.put(key, value)
        if not isinstance(value, dict) or "login" not in value:
            return
        with self._lock:
            if self._db is None:
                return
            now = time.time()
            self._db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            self._db.execute(
                """
                INSERT INTO sessions(key_hash, login, expires_at) VALUES (?, ?, ?)
                ON CONFLICT(key_hash) DO UPDATE SET
                    login = excluded.login,
                    expires_at = excluded.expires_at
                """,
                (self._key_hash(key), value["login"], now + self._ttl),
            )
            self._db.execute(
                "DELETE FROM sessions WHERE key_hash NOT IN "
                "(SELECT key_hash FROM sessions ORDER BY expires_at DESC LIMIT ?)",
                (self._max_items,),
            )
            self._db.commit()

    def get(self, key):
        session = self._memory.get(key)
        if session is not None:
            return session
        if not key:
            return None
        with self._lock:
            if self._db is None:
                return None
            row = self._db.execute(
                "SELECT login, expires_at FROM sessions WHERE key_hash = ? AND expires_at > ?",
                (self._key_hash(key), time.time()),
            ).fetchone()
        if row is None:
            return None
        session = {"login": row[0]}
        # кэшируем восстановленную сессию в памяти с остатком её срока, чтобы
        # каждый запрос после рестарта не ходил на диск; срок не продлевается
        remaining = row[1] - time.time()
        if remaining > 0:
            self._memory._items[key] = (session, time.monotonic() + remaining)
        return session

    def pop(self, key):
        value = self._memory.pop(key)
        if key:
            with self._lock:
                if self._db is not None:
                    self._db.execute(
                        "DELETE FROM sessions WHERE key_hash = ?", (self._key_hash(key),)
                    )
                    self._db.commit()
        return value

    def __contains__(self, key):
        return self.get(key) is not None
