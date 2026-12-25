import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "rooms.db"))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def storage(client):
    return client.app.state.storage
