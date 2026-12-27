import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import snapshots

MAX_ROOM_BYTES = 128 * 1024 * 1024
ROOM_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
# как часто фиксировать чтение комнаты на диске (не чаще раза в час на комнату)
ACTIVITY_TOUCH_INTERVAL_SECONDS = 60 * 60
# глобальные квоты тома /data: суммарный объём обновлений и число комнат
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_ROOMS = 1000


class StorageFullError(RuntimeError):
    """Глобальная квота хранилища (объём или число комнат) исчерпана."""


class GenerationMismatchError(RuntimeError):
    """Клиент привязан к устаревшему поколению комнаты."""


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
CREATE INDEX IF NOT EXISTS idx_updates_room_created ON updates(room_id, created_at);
CREATE TABLE IF NOT EXISTS gists (
    room_id TEXT PRIMARY KEY REFERENCES rooms(id),
    gist_id TEXT NOT NULL,
    html_url TEXT NOT NULL,
    owner TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_activity (
    room_id TEXT PRIMARY KEY,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_sizes (
    room_id TEXT PRIMARY KEY REFERENCES rooms(id),
    bytes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS room_snapshots (
    room_id TEXT PRIMARY KEY REFERENCES rooms(id),
    seq INTEGER NOT NULL,
    snapshot_base64 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _now():
    return datetime.now(UTC).isoformat()


class Storage:
    def __init__(
        self,
        db_path,
        max_room_bytes=MAX_ROOM_BYTES,
        max_total_bytes=MAX_TOTAL_BYTES,
        max_rooms=MAX_ROOMS,
    ):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._closed = False
        self.max_room_bytes = max_room_bytes
        self.max_total_bytes = max_total_bytes
        self.max_rooms = max_rooms
        self._room_bytes = {}
        self._activity_touches = {}
        # комнаты, уже существующие в этом экземпляре: append не повторяет
        # INSERT OR IGNORE INTO rooms на каждую правку
        self._known_rooms = set()
        # счётчик seq в памяти: первый апдейт комнаты читает MAX(seq),
        # дальше номер выдаётся без лишнего запроса на каждое нажатие
        self._room_seq = {}
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            self._migrate_schema()
            self._migrate_room_sizes()
            self._known_rooms = {
                row[0] for row in self._conn.execute("SELECT id FROM rooms").fetchall()
            }
            self._room_count = self._conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
            # суммарный объём берётся из персистентных счётчиков, а не полным
            # сканированием blobs на каждом старте
            self._total_bytes = self._conn.execute(
                "SELECT COALESCE(SUM(bytes), 0) FROM room_sizes"
            ).fetchone()[0]

    def _migrate_schema(self):
        room_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(rooms)")}
        if "generation" not in room_columns:
            self._conn.execute("ALTER TABLE rooms ADD COLUMN generation TEXT")
        update_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(updates)")}
        if "client_id" not in update_columns:
            self._conn.execute("ALTER TABLE updates ADD COLUMN client_id TEXT")
        if "update_id" not in update_columns:
            self._conn.execute("ALTER TABLE updates ADD COLUMN update_id TEXT")
        legacy = self._conn.execute("SELECT id FROM rooms WHERE generation IS NULL").fetchall()
        if legacy:
            self._conn.executemany(
                "UPDATE rooms SET generation = ? WHERE id = ?",
                [(uuid.uuid4().hex, row[0]) for row in legacy],
            )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_updates_client_update "
            "ON updates(room_id, client_id, update_id) WHERE update_id IS NOT NULL"
        )
        self._conn.commit()

    def _migrate_room_sizes(self):
        """Разовый перенос старых БД: счётчики размеров для комнат без них.

        Данные не меняются: полное сканирование выполняется только один раз
        при первом старте после обновления, дальше счётчики поддерживаются
        инкрементально в тех же транзакциях, что и правки.
        """
        legacy = self._conn.execute(
            "SELECT 1 FROM rooms WHERE id NOT IN (SELECT room_id FROM room_sizes) LIMIT 1"
        ).fetchone()
        if legacy is None:
            return
        self._conn.execute(
            """
            INSERT OR IGNORE INTO room_sizes(room_id, bytes)
            SELECT room_id, SUM(LENGTH(update_base64)) FROM updates
            WHERE room_id IN (
                SELECT id FROM rooms WHERE id NOT IN (SELECT room_id FROM room_sizes)
            )
            GROUP BY room_id
            """
        )
        self._conn.execute(
            """
            INSERT OR IGNORE INTO room_sizes(room_id, bytes)
            SELECT id, 0 FROM rooms WHERE id NOT IN (SELECT room_id FROM room_sizes)
            """
        )
        self._conn.commit()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    def ensure_room(self, room_id):
        with self._lock:
            self._ensure_room_locked(room_id)

    def _ensure_room_locked(self, room_id):
        if room_id in self._known_rooms:
            return
        exists = self._conn.execute(
            "SELECT 1 FROM rooms WHERE id = ?", (room_id,)
        ).fetchone()
        if exists is not None:
            self._known_rooms.add(room_id)
            return
        if self._room_count >= self.max_rooms:
            raise StorageFullError("достигнут лимит числа комнат")
        try:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO rooms(id, created_at, generation) VALUES (?, ?, ?)",
                (room_id, _now(), uuid.uuid4().hex),
            )
            created = bool(cursor.rowcount)
            if created:
                self._conn.execute(
                    "INSERT OR IGNORE INTO room_sizes(room_id, bytes) VALUES (?, 0)", (room_id,)
                )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        # счётчики меняются только после успешного коммита
        if created:
            self._room_count += 1
        self._known_rooms.add(room_id)

    def create_room(self, room_id=None, initial_updates=None):
        if room_id is None:
            room_id = uuid.uuid4().hex
        if initial_updates:
            now = _now()
            # квота считается по строковым данным; не-строки доходят до INSERT
            # и откатывают всю транзакцию (NOT NULL), а не падают раньше времени
            size = sum(len(update) for update in initial_updates if isinstance(update, str))
            with self._lock:
                if self._room_count >= self.max_rooms:
                    raise StorageFullError("достигнут лимит числа комнат")
                if self._total_bytes + size > self.max_total_bytes:
                    raise StorageFullError("глобальный лимит хранилища исчерпан")
                try:
                    self._conn.execute(
                        "INSERT INTO rooms(id, created_at, generation) VALUES (?, ?, ?)",
                        (room_id, now, uuid.uuid4().hex),
                    )
                    self._conn.executemany(
                        "INSERT INTO updates(room_id, seq, update_base64, created_at) VALUES (?, ?, ?, ?)",
                        ((room_id, seq, update, now) for seq, update in enumerate(initial_updates, 1)),
                    )
                    # персистентный счётчик квоты пишется в той же транзакции,
                    # чтобы объём импорта учитывался и после рестарта
                    self._persist_size_locked(room_id, size)
                    self._conn.commit()
                except BaseException:
                    self._conn.rollback()
                    raise
                # счётчики меняются только после успешного коммита:
                # ошибка импорта откатывает и данные, и квоту
                self._room_count += 1
                self._total_bytes += size
                self._room_bytes[room_id] = size
                self._room_seq[room_id] = len(initial_updates)
                self._known_rooms.add(room_id)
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
                "SELECT bytes FROM room_sizes WHERE room_id = ?", (room_id,)
            ).fetchone()
            if row is not None:
                size = row["bytes"]
            else:
                # комната без счётчика (создана вне Storage): разовый подсчёт
                size = self._conn.execute(
                    "SELECT COALESCE(SUM(LENGTH(update_base64)), 0) AS size FROM updates WHERE room_id = ?",
                    (room_id,),
                ).fetchone()["size"]
                if self._conn.execute(
                    "SELECT 1 FROM rooms WHERE id = ?", (room_id,)
                ).fetchone() is not None:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO room_sizes(room_id, bytes) VALUES (?, ?)",
                        (room_id, size),
                    )
                    self._conn.commit()
            self._room_bytes[room_id] = size
        return self._room_bytes[room_id]

    def room_bytes(self, room_id):
        with self._lock:
            return self._bytes_locked(room_id)

    def touch_room(self, room_id):
        """Отметить активность комнаты (в т.ч. чтение), продлевая срок хранения.

        Запись на диск не чаще ACTIVITY_TOUCH_INTERVAL_SECONDS на комнату,
        чтобы частые poll/history не создавали поток мелких транзакций.
        """
        with self._lock:
            self._touch_room_locked(room_id)

    def _touch_room_locked(self, room_id):
        now = time.monotonic()
        last = self._activity_touches.get(room_id)
        if last is not None and now - last < ACTIVITY_TOUCH_INTERVAL_SECONDS:
            return
        self._conn.execute(
            """
            INSERT INTO room_activity(room_id, last_seen) VALUES (?, ?)
            ON CONFLICT(room_id) DO UPDATE SET last_seen = excluded.last_seen
            """,
            (room_id, _now()),
        )
        self._conn.commit()
        self._activity_touches[room_id] = now

    def get_room(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT id, created_at FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
        if row is None:
            return None
        return {"roomId": row["id"], "createdAt": row["created_at"]}

    def _persist_size_locked(self, room_id, size):
        self._conn.execute(
            """
            INSERT INTO room_sizes(room_id, bytes) VALUES (?, ?)
            ON CONFLICT(room_id) DO UPDATE SET bytes = excluded.bytes
            """,
            (room_id, size),
        )

    def find_client_update(self, room_id, client_id, update_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, update_base64 FROM updates "
                "WHERE room_id = ? AND client_id = ? AND update_id = ?",
                (room_id, client_id, update_id),
            ).fetchone()
        if row is None:
            return None
        return {"seq": row["seq"], "update": row["update_base64"]}

    def append_update(
        self, room_id, update_base64, client_id=None, update_id=None, expected_generation=None
    ):
        size = len(update_base64)
        with self._lock:
            if expected_generation is not None:
                room = self._conn.execute(
                    "SELECT generation FROM rooms WHERE id = ?", (room_id,)
                ).fetchone()
                if room is None or room["generation"] != expected_generation:
                    raise GenerationMismatchError("поколение комнаты изменилось")
            if update_id is not None:
                existing = self._conn.execute(
                    "SELECT seq, update_base64 FROM updates "
                    "WHERE room_id = ? AND client_id = ? AND update_id = ?",
                    (room_id, client_id, update_id),
                ).fetchone()
                if existing is not None:
                    if existing["update_base64"] == update_base64:
                        return existing["seq"]
                    client_id = None
                    update_id = None
            if self._total_bytes + size > self.max_total_bytes:
                raise StorageFullError("глобальный лимит хранилища исчерпан")
            try:
                created = False
                if room_id not in self._known_rooms:
                    cursor = self._conn.execute(
                        "INSERT OR IGNORE INTO rooms(id, created_at, generation) VALUES (?, ?, ?)",
                        (room_id, _now(), uuid.uuid4().hex),
                    )
                    created = bool(cursor.rowcount)
                    if created:
                        if self._room_count >= self.max_rooms:
                            raise StorageFullError("достигнут лимит числа комнат")
                        self._conn.execute(
                            "INSERT OR IGNORE INTO room_sizes(room_id, bytes) VALUES (?, 0)",
                            (room_id,),
                        )
                seq = self._room_seq.get(room_id)
                if seq is None:
                    seq = self._conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                        (room_id,),
                    ).fetchone()["seq"]
                seq += 1
                # размер комнаты до вставки новой строки: иначе новая правка
                # учитывалась бы дважды (в SUM и в прибавляемом размере)
                room_size = self._bytes_locked(room_id)
                if update_id is None:
                    self._conn.execute(
                        "INSERT INTO updates(room_id, seq, update_base64, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (room_id, seq, update_base64, _now()),
                    )
                else:
                    self._conn.execute(
                        "INSERT INTO updates(room_id, seq, update_base64, created_at, "
                        "client_id, update_id) VALUES (?, ?, ?, ?, ?, ?)",
                        (room_id, seq, update_base64, _now(), client_id, update_id),
                    )
                self._persist_size_locked(room_id, room_size + size)
                self._conn.commit()
            except sqlite3.IntegrityError:
                self._conn.rollback()
                existing = self._conn.execute(
                    "SELECT seq, update_base64 FROM updates "
                    "WHERE room_id = ? AND client_id = ? AND update_id = ?",
                    (room_id, client_id, update_id),
                ).fetchone()
                if existing is None or existing["update_base64"] != update_base64:
                    raise
                return existing["seq"]
            except BaseException:
                # ошибка записи откатывает и данные, и счётчики квоты
                self._conn.rollback()
                raise
            # счётчики меняются только после успешного коммита
            if created:
                self._room_count += 1
            self._known_rooms.add(room_id)
            self._room_bytes[room_id] = room_size + size
            self._room_seq[room_id] = seq
            self._total_bytes += size
        return seq

    def get_updates_since(self, room_id, after, limit):
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, update_base64 FROM updates WHERE room_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (room_id, after, limit),
            ).fetchall()
        return [{"seq": row["seq"], "update": row["update_base64"]} for row in rows]

    def room_generation(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT generation FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
        if row is None:
            return None
        return row["generation"]

    def history_page(self, room_id, after, limit):
        with self._lock:
            self._ensure_room_locked(room_id)
            self._touch_room_locked(room_id)
            rows = self._conn.execute(
                "SELECT seq, update_base64 FROM updates WHERE room_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (room_id, after, limit),
            ).fetchall()
            last = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()["seq"]
            room = self._conn.execute(
                "SELECT generation FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
        return {
            "updates": [{"seq": row["seq"], "update": row["update_base64"]} for row in rows],
            "lastSeq": last,
            "generation": room["generation"] if room is not None else None,
        }

    def get_snapshot(self, room_id):
        """Серверный снимок комнаты: {"seq": N, "data": base64} или None.

        Снимок — производные данные: журнал updates не усекается, квоты
        комнаты/тома не затрагиваются (снимок строго меньше истории комнаты
        и удаляется вместе с комнатой).
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, snapshot_base64 FROM room_snapshots WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        if row is None:
            return None
        return {"seq": row["seq"], "data": row["snapshot_base64"]}

    def snapshot_page(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, snapshot_base64 FROM room_snapshots WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            room = self._conn.execute(
                "SELECT generation FROM rooms WHERE id = ?", (room_id,)
            ).fetchone()
            last = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()["seq"]
        snapshot = None
        if row is not None and row["seq"] <= last:
            snapshot = {"seq": row["seq"], "data": row["snapshot_base64"]}
        return {
            "snapshot": snapshot,
            "generation": room["generation"] if room is not None else None,
        }

    def save_snapshot(self, room_id, seq, snapshot_base64, expected_generation=None):
        with self._lock:
            if expected_generation is not None:
                room = self._conn.execute(
                    "SELECT generation FROM rooms WHERE id = ?", (room_id,)
                ).fetchone()
                if room is None or room["generation"] != expected_generation:
                    return False
            last = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()["seq"]
            if seq > last:
                return False
            # более старый снимок не перетирает более новый (параллельные сборки)
            self._conn.execute(
                """
                INSERT INTO room_snapshots(room_id, seq, snapshot_base64, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    seq = excluded.seq,
                    snapshot_base64 = excluded.snapshot_base64,
                    created_at = excluded.created_at
                WHERE excluded.seq > room_snapshots.seq
                """,
                (room_id, seq, snapshot_base64, _now()),
            )
            self._conn.commit()
        return True

    def last_seq(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM updates WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        return row["seq"]

    def save_gist(self, room_id, gist_id, html_url, owner):
        with self._lock:
            try:
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO rooms(id, created_at, generation) VALUES (?, ?, ?)",
                    (room_id, _now(), uuid.uuid4().hex),
                )
                created = bool(cursor.rowcount)
                if created and self._room_count >= self.max_rooms:
                    raise StorageFullError("достигнут лимит числа комнат")
                self._conn.execute(
                    "INSERT OR IGNORE INTO room_sizes(room_id, bytes) VALUES (?, 0)", (room_id,)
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
            except BaseException:
                self._conn.rollback()
                raise
            if created:
                self._room_count += 1
            self._known_rooms.add(room_id)

    def cleanup_old_rooms(self, max_age_seconds):
        cutoff = (datetime.now(UTC) - timedelta(seconds=max_age_seconds)).isoformat()
        with self._lock:
            # MAX(created_at) на комнату берётся точечно по индексу
            # idx_updates_room_created, без полного сканирования blobs
            rows = self._conn.execute(
                """
                SELECT rooms.id FROM rooms
                LEFT JOIN room_activity ON room_activity.room_id = rooms.id
                WHERE MAX(
                    rooms.created_at,
                    COALESCE(
                        (SELECT MAX(created_at) FROM updates WHERE updates.room_id = rooms.id),
                        ''
                    ),
                    COALESCE(room_activity.last_seen, '')
                ) < ?
                """,
                (cutoff,),
            ).fetchall()
            try:
                for row in rows:
                    room_id = row["id"]
                    self._conn.execute("DELETE FROM updates WHERE room_id = ?", (room_id,))
                    self._conn.execute("DELETE FROM gists WHERE room_id = ?", (room_id,))
                    self._conn.execute("DELETE FROM room_activity WHERE room_id = ?", (room_id,))
                    # персистентный счётчик квоты освобождается вместе с комнатой,
                    # иначе после рестарта объём удалённых комнат занимал бы квоту
                    self._conn.execute("DELETE FROM room_sizes WHERE room_id = ?", (room_id,))
                    self._conn.execute("DELETE FROM room_snapshots WHERE room_id = ?", (room_id,))
                    self._conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
                    self._room_bytes.pop(room_id, None)
                    self._activity_touches.pop(room_id, None)
                    self._room_seq.pop(room_id, None)
                    self._known_rooms.discard(room_id)
                    snapshots.forget_room(room_id)
                self._conn.execute(
                    "DELETE FROM room_activity WHERE room_id NOT IN (SELECT id FROM rooms)"
                )
                self._conn.execute(
                    "DELETE FROM room_sizes WHERE room_id NOT IN (SELECT id FROM rooms)"
                )
                self._conn.execute(
                    "DELETE FROM room_snapshots WHERE room_id NOT IN (SELECT id FROM rooms)"
                )
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            # счётчики пересчитываются по компактным таблицам после коммита:
            # без полного сканирования blobs и без накопления дрейфа
            self._room_count = self._conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
            self._total_bytes = self._conn.execute(
                "SELECT COALESCE(SUM(bytes), 0) FROM room_sizes"
            ).fetchone()[0]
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
