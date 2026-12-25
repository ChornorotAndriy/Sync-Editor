from app.sessions import TTLStore


def test_put_and_get():
    store = TTLStore(60, 10)
    store.put("k", {"a": 1})
    assert store.get("k") == {"a": 1}
    assert "k" in store


def test_missing_key():
    store = TTLStore(60, 10)
    assert store.get("missing") is None
    assert "missing" not in store


def test_expired_item_is_gone():
    store = TTLStore(-1, 10)
    store.put("k", "v")
    assert store.get("k") is None
    assert "k" not in store


def test_pop_removes_item():
    store = TTLStore(60, 10)
    store.put("k", "v")
    assert store.pop("k") == "v"
    assert store.get("k") is None
    assert store.pop("k") is None


def test_pop_of_expired_item_returns_none():
    store = TTLStore(-1, 10)
    store.put("k", "v")
    assert store.pop("k") is None


def test_oldest_item_is_evicted_at_capacity():
    store = TTLStore(60, 2)
    store.put("a", 1)
    store.put("b", 2)
    store.put("c", 3)
    assert store.get("a") is None
    assert store.get("b") == 2
    assert store.get("c") == 3


def test_put_purges_expired_items(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("app.sessions.time.monotonic", lambda: now[0])
    store = TTLStore(60, 10)
    store.put("old", 1)
    now[0] += 61
    store.put("new", 2)
    assert "old" not in store
    assert store.get("new") == 2
