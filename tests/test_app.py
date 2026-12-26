from fastapi.testclient import TestClient

from app.main import app


def test_health():
    assert TestClient(app).get("/health").json() == {"status": "ok"}


def test_database_is_opened_at_startup(monkeypatch):
    opened = []
    monkeypatch.setattr("app.main.get_db", lambda: opened.append(True))
    monkeypatch.setattr("app.chat_api.get_agent", lambda: None)
    with TestClient(app):
        assert opened == [True]
