OLD_TIMESTAMP = "2000-01-01T00:00:00+00:00"


def test_room_bytes_tracks_updates(storage):
    storage.ensure_room("demo")
    assert storage.room_bytes("demo") == 0
    storage.append_update("demo", "Zmlyc3Q=")
    assert storage.room_bytes("demo") == 8
    storage.append_update("demo", "c2Vjb25k")
    assert storage.room_bytes("demo") == 16


def test_cleanup_removes_only_stale_rooms(storage):
    storage.ensure_room("old")
    storage.append_update("old", "dXBkYXRl")
    storage.save_gist("old", "g1", "https://gist.github.com/g1", "Andriy")
    storage.ensure_room("fresh")
    storage._conn.execute(
        "UPDATE rooms SET created_at = ? WHERE id = ?", (OLD_TIMESTAMP, "old")
    )
    storage._conn.execute(
        "UPDATE updates SET created_at = ? WHERE room_id = ?", (OLD_TIMESTAMP, "old")
    )
    storage._conn.commit()

    removed = storage.cleanup_old_rooms(30 * 24 * 60 * 60)

    assert removed == 1
    assert storage.get_room("old") is None
    assert storage.get_updates_since("old", 0, 10) == []
    assert storage.get_gist("old") is None
    assert storage.get_room("fresh") is not None


def test_cleanup_keeps_rooms_with_recent_activity(storage):
    storage.ensure_room("demo")
    storage._conn.execute(
        "UPDATE rooms SET created_at = ? WHERE id = ?", (OLD_TIMESTAMP, "demo")
    )
    storage._conn.commit()
    storage.append_update("demo", "dXBkYXRl")

    assert storage.cleanup_old_rooms(30 * 24 * 60 * 60) == 0
    assert storage.get_room("demo") is not None
