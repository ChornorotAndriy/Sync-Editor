import base64

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import HISTORY_DEFAULT_LIMIT
from app.main import create_app
from conftest import sign_in


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def hello(client_id="c1", last_seq=0, name="Andriy"):
    return {
        "type": "hello",
        "clientId": client_id,
        "lastSeq": last_seq,
        "user": {"name": name, "color": "#00ff00"},
    }


def test_connection_without_hello_is_rejected(client):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json({"type": "update", "update": b64("text")})
        with pytest.raises(WebSocketDisconnect) as disconnect:
            ws.receive_json()
        assert disconnect.value.code == 1002


def test_history_catchup_starts_after_last_seq(client, storage):
    storage.ensure_room("demo")
    storage.append_update("demo", b64("first"))
    second = storage.append_update("demo", b64("second"))

    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello(last_seq=1))
        history = ws.receive_json()
        assert history["type"] == "history"
        assert [item["seq"] for item in history["updates"]] == [second]

        presence = ws.receive_json()
        assert presence["type"] == "presence-list"
        assert presence["users"][0]["name"] == "Andriy (ChornorotAndriy)"


def test_ws_catchup_is_paginated(client, storage):
    storage.ensure_room("demo")
    for _ in range(HISTORY_DEFAULT_LIMIT + 1):
        storage.append_update("demo", b64("x"))

    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        first = ws.receive_json()
        assert first["type"] == "history"
        assert len(first["updates"]) == HISTORY_DEFAULT_LIMIT
        assert first["updates"][-1]["seq"] == HISTORY_DEFAULT_LIMIT

        second = ws.receive_json()
        assert second["type"] == "history"
        assert [item["seq"] for item in second["updates"]] == [HISTORY_DEFAULT_LIMIT + 1]

        assert ws.receive_json()["type"] == "presence-list"


def test_ws_room_creation_is_rate_limited(client):
    for i in range(5):
        with client.websocket_connect(f"/ws/room{i}") as ws:
            ws.send_json(hello())
            ws.receive_json()
            ws.receive_json()

    with client.websocket_connect("/ws/room5") as ws:
        ws.send_json(hello())
        with pytest.raises(WebSocketDisconnect) as disconnect:
            ws.receive_json()
        assert disconnect.value.code == 1008

    with client.websocket_connect("/ws/room0") as ws:
        ws.send_json(hello())
        assert ws.receive_json()["type"] == "history"


def test_ws_requires_session(anon_client):
    with anon_client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        with pytest.raises(WebSocketDisconnect) as disconnect:
            ws.receive_json()
        assert disconnect.value.code == 1008


def test_ws_empty_name_shows_github_login(client):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello(name=""))
        ws.receive_json()
        presence = ws.receive_json()
        assert presence["users"][0]["name"] == "ChornorotAndriy"


def test_ws_closes_when_room_is_full(tmp_path, github_mock):
    app = create_app(db_path=str(tmp_path / "rooms.db"), github=github_mock, max_room_bytes=10)
    with TestClient(app) as full_client:
        sign_in(full_client)
        with full_client.websocket_connect("/ws/demo") as ws:
            ws.send_json(hello())
            ws.receive_json()
            ws.receive_json()

            ws.send_json({"type": "update", "update": b64("x" * 20)})
            with pytest.raises(WebSocketDisconnect) as disconnect:
                ws.receive_json()
            assert disconnect.value.code == 1008


def test_update_is_persisted_and_broadcast(client, storage):
    payload = b64("hello room")

    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        assert ws.receive_json()["type"] == "history"
        assert ws.receive_json()["type"] == "presence-list"

        ws.send_json({"type": "update", "update": payload})
        message = ws.receive_json()
        assert message["type"] == "update"
        assert message["clientId"] == "c1"
        assert message["seq"] == 1
        assert message["update"] == payload

    assert storage.last_seq("demo") == 1


def test_invalid_updates_are_ignored(client, storage):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        ws.receive_json()
        ws.receive_json()

        ws.send_json({"type": "update", "update": "not base64!!!"})
        ws.send_json({"type": "update", "update": ""})
        ws.send_json({"type": "update"})
        ws.send_json({"type": "presence", "user": "not a dict"})
        ws.send_json({"type": "update", "update": b64("valid")})

        assert ws.receive_json()["seq"] == 1

    assert storage.last_seq("demo") == 1


def test_oversized_update_is_ignored(client, storage):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        ws.receive_json()
        ws.receive_json()

        ws.send_json({"type": "update", "update": b64("x" * (300 * 1024))})
        ws.send_json({"type": "update", "update": b64("valid")})

        assert ws.receive_json()["seq"] == 1

    assert storage.last_seq("demo") == 1


def test_update_at_size_limit_is_accepted(client, storage):
    payload = b64("x" * (256 * 1024))

    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        ws.receive_json()
        ws.receive_json()

        ws.send_json({"type": "update", "update": payload})
        message = ws.receive_json()
        assert message["seq"] == 1
        assert message["update"] == payload

    assert storage.last_seq("demo") == 1


def test_update_just_over_limit_is_ignored(client, storage):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello())
        ws.receive_json()
        ws.receive_json()

        ws.send_json({"type": "update", "update": b64("x" * (256 * 1024 + 1))})
        ws.send_json({"type": "update", "update": b64("valid")})

        assert ws.receive_json()["seq"] == 1

    assert storage.last_seq("demo") == 1


def test_presence_message_updates_the_user_list(client):
    with client.websocket_connect("/ws/demo") as ws:
        ws.send_json(hello(name="First"))
        ws.receive_json()
        assert ws.receive_json()["users"][0]["name"] == "First (ChornorotAndriy)"

        ws.send_json({"type": "presence", "user": {"name": "Renamed", "color": "#123456"}})
        presence = ws.receive_json()
        assert presence["type"] == "presence-list"
        assert presence["users"][0]["name"] == "Renamed (ChornorotAndriy)"
