import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_ROOM_BYTES = 128 * 1024 * 1024
ROOM_MAX_AGE_SECONDS = 30 * 24 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    seq INTEGER NOT NULL,
    update_base64 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_updates_room_seq ON updates(room_id, seq);
CREATE TABLE IF NOT EXISTS gists (
    room_id TEXT PRIMARY KEY REFERENCES rooms(id),
    gist_id TEXT NOT NULL,
    html_url TEXT NOT NULL,
    owner TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


class Storage:
    def __init__(self, db_path, max_room_bytes=MAX_ROOM_BYTES):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._closed = False
        self.max_room_bytes = max_room_bytes
        self._room_bytes = {}
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    def ensure_room(self, room_id):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO rooms(id, created_at) VALUES (?, ?)",
                (room_id, _now()),
            )
            self._conn.commit()

    def create_room(self, room_id=None, initial_updates=None):
        if room_id is None:
            room_id = uuid.uuid4().hex
        if initial_updates:
            now = _now()
            with self._lock, self._conn:
                self._conn.execute("INSERT INTO rooms(id, created_at) VALUES (?, ?)", (room_id, now))
                self._conn.executemany(
                    "INSERT INTO updates(room_id, seq, update_base64, created_at) VALUES (?, ?, ?, ?)",
                    ((room_id, seq, update, now) for seq, update in enumerate(initial_updates, 1)),
                )
        else:
            self.ensure_room(room_id)
        return self.get_room(room_id)

    def room_exists(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
        return row is not None

    def _bytes_locked(self, room_id):
        if room_id not in self._room_bytes:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(LENGTH(update_base64)), 0) AS size FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            self._room_bytes[room_id] = row["size"]
        return self._room_bytes[room_id]

    def room_bytes(self, room_id):
        with self._lock:
            return self._bytes_locked(room_id)

    def get_room(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT id, created_at FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
        if row is None:
            return None
        return {"roomId": row["id"], "createdAt": row["created_at"]}

    def append_update(self, room_id, update_base64):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO rooms(id, created_at) VALUES (?, ?)",
                (room_id, _now()),
            )
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            seq = row["seq"] + 1
            self._conn.execute(
                "INSERT INTO updates(room_id, seq, update_base64, created_at) VALUES (?, ?, ?, ?)",
                (room_id, seq, update_base64, _now()),
            )
            self._room_bytes[room_id] = self._bytes_locked(room_id) + len(update_base64)
            self._conn.commit()
        return seq

    def get_updates_since(self, room_id, after, limit):
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, update_base64 FROM updates WHERE room_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (room_id, after, limit),
            ).fetchall()
        return [{"seq": row["seq"], "update": row["update_base64"]} for row in rows]

    def last_seq(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        return row["seq"]

    def save_gist(self, room_id, gist_id, html_url, owner):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO rooms(id, created_at) VALUES (?, ?)",
                (room_id, _now()),
            )
            self._conn.execute(
                """
                INSERT INTO gists(room_id, gist_id, html_url, owner, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    gist_id = excluded.gist_id,
                    html_url = excluded.html_url,
                    owner = excluded.owner,
                    updated_at = excluded.updated_at
                """,
                (room_id, gist_id, html_url, owner, _now()),
            )
            self._conn.commit()

    def cleanup_old_rooms(self, max_age_seconds):
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT rooms.id FROM rooms
                LEFT JOIN (
                    SELECT room_id, MAX(created_at) AS last_activity
                    FROM updates GROUP BY room_id
                ) activity ON activity.room_id = rooms.id
                WHERE COALESCE(activity.last_activity, rooms.created_at) < ?
                """,
                (cutoff,),
            ).fetchall()
            for row in rows:
                room_id = row["id"]
                self._conn.execute("DELETE FROM updates WHERE room_id = ?", (room_id,))
                self._conn.execute("DELETE FROM gists WHERE room_id = ?", (room_id,))
                self._conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
                self._room_bytes.pop(room_id, None)
            self._conn.commit()
        return len(rows)

    def get_gist(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT gist_id, html_url, owner, updated_at FROM gists WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["gist_id"],
            "url": row["html_url"],
            "owner": row["owner"],
            "updatedAt": row["updated_at"],
        }
