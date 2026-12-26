"""Ops console: login, filters, takeover and metrics."""
import pytest
from fastapi.testclient import TestClient

from app import chat_api, ops_api
from app.agent import Agent
from app.main import app
from app.ops_api import metrics
from app.texts import TEXTS
from app.tms import TMSRejected, TMSUnavailable
from tests.test_agent import db  # noqa: F401 (a fixture)
from tests.test_chat import NOW, agent, ndr  # noqa: F401


@pytest.fixture
def web(agent, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPS_PASSWORD", "desk-pass")
    monkeypatch.delenv("OPS_USERNAME", raising=False)
    monkeypatch.setattr(ops_api.time, "sleep", lambda seconds: None)
    for module in (chat_api, ops_api):
        monkeypatch.setattr(module, "get_db", lambda: agent.db)
    monkeypatch.setattr(chat_api, "get_agent", lambda: agent)
    return TestClient(app)


@pytest.fixture
def desk(web):
    assert web.post("/api/ops/login", json={"username": "ops", "password": "desk-pass"}).status_code == 200
    return web


def act(desk, id, action, **body):
    return desk.post(f"/api/ops/chats/{id}/{action}", json=body)


# ---- login ----

def test_nothing_is_readable_without_login(web, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    for path in ("chats", f"chats/{id}", "insights", "export.csv"):
        assert web.get(f"/api/ops/{path}").status_code == 401
    for action in ("take-over", "hand-back", "done", "messages"):
        assert web.post(f"/api/ops/chats/{id}/{action}", json={"text": "hi"}).status_code == 401
    assert agent.db.get_conversation(id)["owner"] == "bot"


@pytest.mark.parametrize("username, password", [("ops", "wrong"), ("admin", "desk-pass"), ("ops", "")])
def test_wrong_login(web, username, password):
    assert web.post("/api/ops/login", json={"username": username, "password": password}).status_code == 401


@pytest.mark.parametrize("cookie", ["", "x", "9999999999.abc", ".", "9999999999."])
def test_made_up_cookies_are_refused(web, cookie):
    assert web.get("/api/ops/chats", headers={"Cookie": f"ops_session={cookie}"}).status_code == 401


def test_expired_and_old_password_sessions_are_refused(desk, monkeypatch):
    assert desk.get("/api/ops/chats").status_code == 200
    old = f"1000.{ops_api._sign('1000')}"
    assert TestClient(app).get("/api/ops/chats", headers={"Cookie": f"ops_session={old}"}).status_code == 401
    monkeypatch.setenv("OPS_PASSWORD", "changed")
    assert desk.get("/api/ops/chats").status_code == 401


# ---- takeover ----

def test_bot_is_silent_during_takeover_and_continues_after(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    assert act(desk, id, "messages", text="Hello").status_code == 409  # not taken over yet
    act(desk, id, "take-over")
    assert agent.handle(id, "tomorrow morning") == []
    assert act(desk, id, "messages", text="Hello, this is Fatima").status_code == 200
    act(desk, id, "hand-back")
    chat = desk.get(f"/api/ops/chats/{id}").json()
    assert [m["sender"] for m in chat["messages"]] == ["bot", "customer", "human", "bot"]
    assert chat["messages"][-1]["text"] == TEXTS["en"]["CUSTOMER_NOT_REACHABLE"]
    assert agent.handle(id, "tomorrow morning")
    types = [e["type"] for e in chat["timeline"]]
    assert "TEAM_TOOK_OVER" in types and "HANDED_BACK_TO_BOT" in types


def test_team_is_warned_about_money(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    act(desk, id, "take-over")
    refused = act(desk, id, "messages", text="We will give 10% discount")
    assert (refused.status_code, refused.json()["detail"]) == (422, "money")
    assert act(desk, id, "messages", text="We can't give a discount", confirmed=True).status_code == 200


def test_team_cannot_message_after_stop(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    agent.handle(id, "STOP")
    act(desk, id, "take-over")
    assert act(desk, id, "messages", text="Hello").status_code == 409


def test_stop_during_a_tms_failure_never_reaches_the_team_queue(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    agent.tms.fail_with = [TMSUnavailable("x")]
    agent.handle(id, "STOP")
    agent.follow_up(NOW, NOW)
    agent.follow_up(NOW, NOW)
    assert desk.get(f"/api/ops/chats/{id}").json()["status"] == "opted_out"
    assert len(agent.db.get_messages(id)) == 3  # hello, STOP, one confirmation


def test_corrected_address_is_shown(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(2, "ADDRESS_ISSUE"))
    agent.handle(id, "Flat 302, Shanti Apartments, near SBI ATM, pincode 411021")
    assert desk.get(f"/api/ops/chats/{id}").json()["new_address"] is None  # not confirmed yet
    agent.handle(id, "yes")
    assert desk.get(f"/api/ops/chats/{id}").json()["new_address"] == "Flat 302, Shanti Apartments, SBI ATM, Pune, 411021"


def test_done_closes_the_chat(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    act(desk, id, "take-over")
    act(desk, id, "done")
    assert desk.get(f"/api/ops/chats/{id}").json()["status"] == "closed"


# ---- booking by the team ----

def test_team_books_once_and_the_customer_is_told(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    slot = {"date": "2026-12-26", "slot": "evening"}
    assert act(desk, id, "book", **slot).status_code == 409  # not taken over
    act(desk, id, "take-over")
    assert desk.get(f"/api/ops/chats/{id}").json()["open_dates"] == ["2026-12-25", "2026-12-26", "2026-12-28"]
    assert act(desk, id, "book", date="2026-12-27", slot="evening").status_code == 409  # Sunday
    assert act(desk, id, "book", **slot).json() == {"result": "booked"}
    assert act(desk, id, "book", date="2026-12-28", slot="morning").status_code == 409  # never twice
    assert list(agent.tms.saved.values()) == [("reattempt", slot)]
    chat = desk.get(f"/api/ops/chats/{id}").json()
    assert "26 Dec" in chat["messages"][-1]["text"] and chat["open_dates"] == []


def test_team_booking_survives_a_lost_answer(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    act(desk, id, "take-over")
    agent.tms.fail_with = [TMSUnavailable("x")]
    assert act(desk, id, "book", date="2026-12-26", slot="evening").json() == {"result": "saving"}
    agent.retry_pending()
    assert len(agent.tms.saved) == 1
    assert agent.db.get_conversation(id)["outcome"] == "reattempt"


def test_rejected_team_booking_does_not_message_the_customer(desk, agent):  # noqa: F811
    id, _ = agent.start(ndr(1))
    act(desk, id, "take-over")
    agent.tms.fail_with = [TMSRejected(422, "no")]
    assert act(desk, id, "book", date="2026-12-26", slot="evening").json() == {"result": "rejected"}
    assert len(agent.db.get_messages(id)) == 1


# ---- insights and export ----

def test_insights(desk, agent):  # noqa: F811
    one, two, three = (agent.start(n)[0] for n in (ndr(1), ndr(2, "ADDRESS_ISSUE"), ndr(3)))
    for id, texts in ((one, ("tomorrow morning", "yes")), (three, ("Cancel it", "yes"))):
        for text in texts:
            agent.handle(id, text)
    data = desk.get("/api/ops/insights").json()
    assert data["funnel"] == {"contacted": 3, "replied": 2, "resolved": 2, "rescued": 1}
    assert data["reasons"] == [{"name": "CUSTOMER_NOT_REACHABLE", "contacted": 2, "rescued": 1},
                               {"name": "ADDRESS_ISSUE", "contacted": 1, "rescued": 0}]
    assert len(data["hours"]) == 12 and data["freight_avoided"] == [150, 200]
    assert sum(h["rescued"] for h in data["hours"]) == 1 and sum(h["returned"] for h in data["hours"]) == 1


def test_export_has_no_personal_data_and_no_formulas(desk, agent):  # noqa: F811
    agent.start(ndr(1) | {"brand": "=cmd()"})
    text = desk.get("/api/ops/export.csv").text
    assert "A1,'=cmd()" in text
    assert "9000000001" not in text and "MG Road" not in text
    desk.post("/api/ops/logout")
    assert desk.get("/api/ops/export.csv").status_code == 401


# ---- list and metrics ----

def test_filters_and_counts(desk, agent):  # noqa: F811
    one, two, three = (agent.start(n)[0] for n in (ndr(1), ndr(2, "ADDRESS_ISSUE"), ndr(3)))
    for text in ("tomorrow morning", "yes"):
        agent.handle(one, text)
    act(desk, two, "take-over")
    test_chat, _ = Agent(agent.db, agent.tms, is_test=True).start(ndr(9))

    def ids(**params):
        return {c["id"] for c in desk.get("/api/ops/chats", params=params).json()["chats"]}

    assert ids() == {one, two, three}
    assert ids(tests=True) == {one, two, three, test_chat}
    assert (ids(status="rescued"), ids(status="team"), ids(status="bot")) == ({one}, {two}, {three})
    assert ids(reason="ADDRESS_ISSUE") == {two} and ids(search="plum a3") == {three}
    body = desk.get("/api/ops/chats", params={"tests": True}).json()
    assert body["counts"]["all"] == 4 and body["metrics"]["contacted"] == 3
    assert body["metrics"]["rescued_percent"] == 33


def test_metrics():
    def chat(outcome, minutes, cost=1.0):
        return {"outcome": outcome, "ai_cost": cost, "created_at": "2026-12-25T10:00:00.000Z",
                "resolved_at": f"2026-12-25T10:{minutes:02}:00.000Z" if outcome else None}
    result = metrics([chat("reattempt", 2), chat("prepaid", 4), chat("rto", 30), chat("opt_out", 1), chat(None, 0)])
    assert result == {"contacted": 5, "resolved": 3, "rescued": 2, "rescued_percent": 40,
                      "minutes_to_resolve": 4.0, "ai_cost_per_rescue": 2.5}
    assert metrics([])["rescued_percent"] is None
