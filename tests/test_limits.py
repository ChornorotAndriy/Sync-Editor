from app.limits import RateLimiter


def test_allows_up_to_limit():
    limiter = RateLimiter(2, 60)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False


def test_keys_are_independent():
    limiter = RateLimiter(1, 60)
    assert limiter.allow("a") is True
    assert limiter.allow("b") is True
    assert limiter.allow("a") is False


def test_window_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("app.limits.time.monotonic", lambda: now[0])
    limiter = RateLimiter(1, 60)
    assert limiter.allow("a") is True
    assert limiter.allow("a") is False
    now[0] += 61
    assert limiter.allow("a") is True


def test_oldest_key_is_evicted_at_capacity():
    limiter = RateLimiter(1, 3600, max_keys=2)
    limiter.allow("a")
    limiter.allow("b")
    limiter.allow("c")
    assert limiter.allow("a") is True
