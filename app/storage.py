import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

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
    def __init__(self, db_path):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._closed = False
        with self._lock:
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

    def create_room(self, room_id=None):
        if room_id is None:
            room_id = uuid.uuid4().hex
        self.ensure_room(room_id)
        return self.get_room(room_id)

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
            self._conn.commit()
        return seq

    def get_updates_since(self, room_id, after):
        # один и тот же метод используется для /history, WS catch-up и long polling
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, update_base64 FROM updates WHERE room_id = ? AND seq > ? ORDER BY seq",
                (room_id, after),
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
