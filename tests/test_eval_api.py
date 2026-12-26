import pytest
from fastapi.testclient import TestClient

from app import eval_api
from app.db import Database
from app.main import app
from app.texts import TEXTS
from app.tms import TMSRejected, TMSUnavailable
from tests.test_agent import FakeTMS

START = "/api/eval/conversations"


class Sandbox(FakeTMS):
    """Every AWB except "missing" has an NDR."""

    def __init__(self, key):
        super().__init__()
        self.key = key

    def get_ndrs_for_awb(self, awb):
        if self.key == "bad":
            raise TMSRejected(401, "")
        if self.key == "down":
            raise TMSUnavailable("x")
        if awb == "missing":
            return []
        ndr = {"awb": awb, "brand": "Plum", "cod_amount": 399, "items": [{"name": "Kurta"}],
               "customer": {"name": "Test", "phone": "9167021521", "preferred_language": "en"},
               "address": {"line1": "1, MG Road", "city": "Pune", "pincode": "411001"}}
        return [ndr | {"ndr_id": awb + "-old", "reason_code": "COD_NOT_READY", "attempted_at": "2026-12-24"},
                ndr | {"ndr_id": awb + "-new", "reason_code": "CUSTOMER_REFUSED", "attempted_at": "2026-12-25"}]


@pytest.fixture
def api(tmp_path, monkeypatch):
    db = Database(f"sqlite:///{tmp_path / 'test.db'}")
    sandboxes = {}
    monkeypatch.setenv("EVAL_ENABLED", "true")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(eval_api, "get_db", lambda: db)
    monkeypatch.setattr(eval_api, "get_tms", lambda key: sandboxes.setdefault(key, Sandbox(key)))
    client = TestClient(app)
    client.sandboxes, client.db = sandboxes, db
    yield client
    db.close()


def start(api, awb="A1", key="k1"):
    return api.post(START, json={"awb": awb, "tms_api_key": key})


def say(api, id, text):
    response = api.post(f"{START}/{id}/messages", json={"text": text})
    assert response.status_code == 200 and set(response.json()) == {"messages"}
    return [m["text"] for m in response.json()["messages"]]


def test_off_unless_enabled(api, monkeypatch):
    monkeypatch.delenv("EVAL_ENABLED")
    assert start(api).status_code == 404


def test_whole_conversation(api):
    body = start(api).json()
    assert set(body) == {"conversation_id", "messages"}
    assert TEXTS["en"]["CUSTOMER_REFUSED"] in body["messages"][0]["text"]  # the newest NDR
    id = body["conversation_id"]
    say(api, id, "I never ordered this. Cancel it.")
    assert api.sandboxes["k1"].saved == {}
    assert say(api, id, "Yes, correct") == [TEXTS["en"]["done_rto"]]
    assert list(api.sandboxes["k1"].saved.values()) == [("rto", {})]  # saved before the reply


def test_each_key_writes_to_its_own_sandbox(api):
    first, second = start(api, "A1", "k1").json(), start(api, "A2", "k2").json()
    say(api, second["conversation_id"], "STOP")
    assert api.sandboxes["k1"].saved == {}
    assert list(api.sandboxes["k2"].saved.values()) == [("opt_out", {})]
    # Same phone number, other shipment: this test chat still works.
    assert say(api, first["conversation_id"], "Cancel it")


def test_starting_twice(api):
    first = start(api).json()
    assert start(api).json() == first  # a repeated request changes nothing
    say(api, first["conversation_id"], "Cancel it")
    assert start(api).json()["conversation_id"] != first["conversation_id"]


def test_no_message_after_stop_even_in_a_new_chat(api):
    say(api, start(api).json()["conversation_id"], "STOP")
    assert start(api).json()["messages"] == []


@pytest.mark.parametrize("awb, key, status", [("missing", "k1", 404), ("A1", "bad", 401), ("A1", "down", 503)])
def test_errors_when_starting(api, awb, key, status):
    assert start(api, awb, key).status_code == status


def test_unknown_conversation(api):
    assert api.post(f"{START}/nope/messages", json={"text": "hi"}).status_code == 404


def test_test_chats_stay_out_of_the_live_retry_job_and_keys_out_of_the_database(api, tmp_path):
    id = start(api, key="secret-key-123").json()["conversation_id"]
    say(api, id, "Cancel it")
    api.sandboxes["secret-key-123"].fail_with = [TMSUnavailable("x")]
    assert say(api, id, "yes") == [TEXTS["en"]["saving"]]
    assert api.db.pending_writes() == []
    assert len(api.db.pending_writes(is_test=True)) == 1
    assert b"secret-key-123" not in (tmp_path / "test.db").read_bytes()
