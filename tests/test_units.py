from app.presence import PresenceStore
from app.rooms import RoomRegistry


def test_presence_expires_after_ttl():
    store = PresenceStore(ttl_seconds=-1)
    store.update("demo", "c1", {"name": "Andriy", "color": "#ffffff"})
    assert store.get_users("demo") == []


def test_presence_defaults_color():
    store = PresenceStore()
    store.update("demo", "c1", {"name": "Andriy"})
    assert store.get_users("demo")[0]["color"] == "#888888"


def test_presence_remove_forgets_empty_room():
    store = PresenceStore()
    store.update("demo", "c1", {"name": "Andriy"})
    store.remove("demo", "c1")
    assert store.get_users("demo") == []


def test_registry_counts_and_forgets_clients():
    registry = RoomRegistry()
    assert registry.clients_count("demo") == 0

    registry.add_client("demo", "c1", None, {"name": "Andriy"})
    registry.add_client("demo", "c2", None, {"name": "Guest"})
    assert registry.clients_count("demo") == 2

    assert registry.remove_client("demo", "c1") is True
    assert registry.clients_count("demo") == 1
    assert registry.remove_client("missing", "c1") is False
