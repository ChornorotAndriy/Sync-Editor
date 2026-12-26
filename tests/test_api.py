def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_room_generates_id(client):
    created = client.post("/api/rooms").json()
    assert created["roomId"]
    assert created["createdAt"]

    room = client.get(f"/api/rooms/{created['roomId']}").json()
    assert room["roomId"] == created["roomId"]
    assert room["clientsCount"] == 0


def test_create_room_accepts_requested_id(client):
    created = client.post("/api/rooms", json={"roomId": "demo"}).json()
    assert created["roomId"] == "demo"


def test_room_creation_is_rate_limited(client):
    for i in range(5):
        assert client.post("/api/rooms", json={"roomId": f"room{i}"}).status_code == 200
    assert client.post("/api/rooms", json={"roomId": "room5"}).status_code == 429
    assert client.post("/api/rooms", json={"roomId": "room0"}).status_code == 200
    assert client.post("/api/rooms").status_code == 429


def test_room_creation_limit_is_per_ip(client):
    for i in range(5):
        response = client.post(
            "/api/rooms", json={"roomId": f"a{i}"}, headers={"X-Forwarded-For": "1.2.3.4"}
        )
        assert response.status_code == 200
    assert client.post(
        "/api/rooms", json={"roomId": "a5"}, headers={"X-Forwarded-For": "1.2.3.4"}
    ).status_code == 429
    assert client.post(
        "/api/rooms", json={"roomId": "b0"}, headers={"X-Forwarded-For": "5.6.7.8"}
    ).status_code == 200


def test_history_returns_updates_after_seq(client, storage):
    storage.ensure_room("demo")
    first = storage.append_update("demo", "Zmlyc3Q=")
    second = storage.append_update("demo", "c2Vjb25k")

    history = client.get("/api/rooms/demo/history").json()
    assert history["lastSeq"] == second
    assert [item["seq"] for item in history["updates"]] == [first, second]

    tail = client.get("/api/rooms/demo/history", params={"after": first}).json()
    assert [item["seq"] for item in tail["updates"]] == [second]


def test_history_of_unknown_room_is_empty(client):
    history = client.get("/api/rooms/missing/history").json()
    assert history == {"updates": [], "lastSeq": 0}


def test_history_is_paginated(client, storage):
    storage.ensure_room("demo")
    for _ in range(5):
        storage.append_update("demo", "dXBkYXRl")

    page = client.get("/api/rooms/demo/history", params={"limit": 2}).json()
    assert [item["seq"] for item in page["updates"]] == [1, 2]
    assert page["lastSeq"] == 5

    page = client.get("/api/rooms/demo/history", params={"after": 2, "limit": 2}).json()
    assert [item["seq"] for item in page["updates"]] == [3, 4]

    page = client.get("/api/rooms/demo/history", params={"after": 4}).json()
    assert [item["seq"] for item in page["updates"]] == [5]

    page = client.get("/api/rooms/demo/history", params={"after": 5}).json()
    assert page["updates"] == []


def test_history_default_limit(client, storage):
    storage.ensure_room("demo")
    for _ in range(250):
        storage.append_update("demo", "dXBkYXRl")

    page = client.get("/api/rooms/demo/history").json()
    assert len(page["updates"]) == 200
    assert page["lastSeq"] == 250


def test_history_rejects_out_of_range_limit(client):
    assert client.get("/api/rooms/demo/history", params={"limit": 0}).status_code == 422
    assert client.get("/api/rooms/demo/history", params={"limit": 1001}).status_code == 422


def test_poll_returns_page_of_backlog(client, storage):
    storage.ensure_room("demo")
    for _ in range(250):
        storage.append_update("demo", "dXBkYXRl")

    page = client.get("/api/rooms/demo/poll", params={"after": 0, "timeout": 1}).json()
    assert len(page["updates"]) == 200

    rest = client.get("/api/rooms/demo/poll", params={"after": 200, "timeout": 1}).json()
    assert len(rest["updates"]) == 50


def test_presence_roundtrip(client):
    body = {"clientId": "c1", "user": {"name": "Andriy", "color": "#ff0000"}}
    assert client.post("/api/rooms/demo/presence", json=body).json() == {"ok": True}

    users = client.get("/api/rooms/demo/presence").json()["users"]
    assert users == [{"clientId": "c1", "name": "Andriy (ChornorotAndriy)", "color": "#ff0000"}]


def test_presence_name_defaults_to_github_login(client):
    body = {"clientId": "c1", "user": {"name": "", "color": "#ff0000"}}
    client.post("/api/rooms/demo/presence", json=body)

    users = client.get("/api/rooms/demo/presence").json()["users"]
    assert users[0]["name"] == "ChornorotAndriy"


def test_endpoints_require_session(anon_client):
    assert anon_client.post("/api/rooms").status_code == 401
    assert anon_client.get("/api/rooms/demo").status_code == 401
    assert anon_client.get("/api/rooms/demo/history").status_code == 401
    assert anon_client.get("/api/rooms/demo/presence").status_code == 401
    assert anon_client.post(
        "/api/rooms/demo/presence", json={"clientId": "c1", "user": {"name": "A", "color": "#fff"}}
    ).status_code == 401
    assert anon_client.get("/api/rooms/demo/poll", params={"timeout": 1}).status_code == 401
    assert anon_client.get("/api/rooms/demo/gist").status_code == 401


def test_pages_redirect_anonymous_to_login(anon_client):
    response = anon_client.get("/", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/api/github/login"

    response = anon_client.get("/room/demo", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/api/github/login?room=demo"


def test_poll_returns_existing_updates_without_waiting(client, storage):
    storage.ensure_room("demo")
    seq = storage.append_update("demo", "dXBkYXRl")

    response = client.get("/api/rooms/demo/poll", params={"after": 0, "timeout": 5})
    assert response.status_code == 200
    assert response.json() == {"after": 0, "updates": [{"seq": seq, "update": "dXBkYXRl"}]}


def test_poll_times_out_with_empty_updates(client):
    response = client.get("/api/rooms/demo/poll", params={"after": 0, "timeout": 1})
    assert response.status_code == 200
    assert response.json() == {"after": 0, "updates": []}


def test_poll_rejects_out_of_range_parameters(client):
    assert client.get("/api/rooms/demo/poll", params={"timeout": 0}).status_code == 422
    assert client.get("/api/rooms/demo/poll", params={"timeout": 60}).status_code == 422
    assert client.get("/api/rooms/demo/poll", params={"after": -1}).status_code == 422


def test_index_and_room_pages_are_served(client):
    for path in ("/", "/room/demo"):
        response = client.get(path)
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]


def test_static_assets_are_served(client):
    assert client.get("/static/js/app.js").status_code == 200
    assert 'href="/static/style.css"' in client.get("/").text
    style = client.get("/static/style.css")
    assert style.status_code == 200
    assert style.headers["content-type"].startswith("text/css")
