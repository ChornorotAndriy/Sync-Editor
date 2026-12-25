from app.github import DEFAULT_CLIENT_ID
from app.main import create_app


def make_app(tmp_path):
    app = create_app(db_path=str(tmp_path / "rooms.db"))
    return app


def close(app):
    app.state.github.close()
    app.state.storage.close()


def test_client_id_defaults_to_the_registered_app(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_CLIENT_ID", raising=False)
    app = make_app(tmp_path)
    assert app.state.github.client_id == DEFAULT_CLIENT_ID == "Iv23likwh4JPTlSGJdDj"
    close(app)


def test_environment_overrides_client_id(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "another-app")
    app = make_app(tmp_path)
    assert app.state.github.client_id == "another-app"
    close(app)


def test_secret_is_never_hardcoded(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_CLIENT_SECRET", raising=False)
    app = make_app(tmp_path)
    assert app.state.github.client_secret == ""
    close(app)


def test_rooms_db_path_creates_missing_directories(tmp_path, monkeypatch):
    # на Fly.io база лежит на томе: /data может быть пустым при первом старте
    target = tmp_path / "data" / "rooms.db"
    monkeypatch.setenv("ROOMS_DB_PATH", str(target))
    app = create_app()
    assert target.exists()
    close(app)
