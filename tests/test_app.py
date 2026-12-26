from fastapi.testclient import TestClient

from app.main import app


def test_health():
    assert TestClient(app).get("/health").json() == {"status": "ok"}


def test_database_is_opened_at_startup(monkeypatch):
    opened = []
    monkeypatch.setattr("app.eval_api.get_db", lambda: opened.append(True))
    with TestClient(app):
        assert opened == [True]
