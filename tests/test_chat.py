"""Chat page API, polling and the single reminder."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import chat_api
from app.agent import Agent
from app.jobs import follow_up_is_due, poll_ndrs
from app.main import app
from app.texts import QUICK, TEXTS
from app.tms import TMSUnavailable
from app.understand import understand_by_rules
from tests.test_agent import FRIDAY, Chat, FakeTMS, db  # noqa: F401 (db is a fixture)

NOW, LATER = timedelta(0), timedelta(hours=1)


def ndr(number, reason="CUSTOMER_NOT_REACHABLE"):
    return {"ndr_id": f"N{number}", "awb": f"A{number}", "brand": "Plum", "reason_code": reason,
            "cod_amount": 399, "attempted_at": "2026-12-25T01:00:00.000Z", "items": [{"name": "Kurta"}],
            "customer": {"name": "Test", "phone": f"900000000{number}", "preferred_language": "en"},
            "address": {"line1": "1, MG Road", "city": "Pune", "pincode": "411001"}}


class TMS(FakeTMS):
    ndrs = [ndr(1), ndr(2, "ADDRESS_ISSUE"), ndr(3)]

    def iter_ndrs(self, **options):
        return iter(self.ndrs)


@pytest.fixture
def agent(db):  # noqa: F811
    rules = lambda text, today, question, facts: understand_by_rules(text, today)
    return Agent(db, TMS(), rules, now=lambda: FRIDAY)


@pytest.fixture
def web(agent, monkeypatch):
    monkeypatch.setattr(chat_api, "get_db", lambda: agent.db)
    monkeypatch.setattr(chat_api, "get_agent", lambda: agent)
    return TestClient(app)


# ---- one reminder, then the team ----

def test_one_reminder_then_the_team(db):  # noqa: F811
    chat = Chat(db)
    chat.agent.follow_up(LATER, LATER)
    assert len(db.get_messages(chat.id)) == 1  # too early
    chat.agent.follow_up(NOW, LATER)
    chat.agent.follow_up(NOW, LATER)
    texts = [m["text"] for m in db.get_messages(chat.id)]
    assert len(texts) == 2 and texts[1].startswith(TEXTS["en"]["reminder"])
    chat.agent.follow_up(NOW, NOW)
    chat.agent.follow_up(NOW, NOW)
    assert chat.row["owner"] == "human"
    assert len(db.get_messages(chat.id)) == 2  # the hand-over sends nothing
    events = [e["type"] for e in db.timeline("A1")]
    assert events.count("REMINDER_SENT") == 1 and events.count("HANDED_TO_TEAM") == 1


def test_no_second_reminder_after_an_answer(db):  # noqa: F811
    chat = Chat(db)
    chat.agent.follow_up(NOW, LATER)
    chat.say("come tomorrow")
    chat.agent.follow_up(NOW, LATER)
    assert sum(TEXTS["en"]["reminder"] in m["text"] for m in db.get_messages(chat.id)) == 1


@pytest.mark.parametrize("messages", [["tomorrow morning", "yes"], ["STOP"], ["you idiots"]])
def test_finished_chats_get_no_reminder(db, messages):  # noqa: F811
    chat = Chat(db)
    chat.say(*messages)
    before = len(db.get_messages(chat.id))
    chat.agent.follow_up(NOW, NOW)
    assert len(db.get_messages(chat.id)) == before


# ---- polling ----

def test_polling_starts_each_ndr_once(agent):
    poll_ndrs(agent)
    poll_ndrs(agent)
    assert agent.db.known_ndr_ids() == {"N1", "N2", "N3"}
    assert [e["type"] for e in agent.db.timeline("A1")].count("MESSAGE_FROM_BOT") == 1


def test_polling_respects_the_pilot_limit(agent):
    assert poll_ndrs(agent, limit=2) is True
    assert poll_ndrs(agent, limit=2) is True
    assert len(agent.db.known_ndr_ids()) == 2


def test_jobs_rest_when_nothing_is_saved(agent):
    assert follow_up_is_due(now=1000, last_run=970, last_saved=900)  # a chat is active
    assert not follow_up_is_due(now=5000, last_run=4970, last_saved=900)
    assert follow_up_is_due(now=5000, last_run=3100, last_saved=900)  # the half-hourly check
    before = agent.db.last_saved = 0
    agent.follow_up(LATER, LATER)
    agent.retry_pending()
    agent.db.chats_with_last_message()
    assert agent.db.last_saved == before  # reading does not count as activity
    agent.start(ndr(1))
    assert agent.db.last_saved > before


def test_retry_job_stops_at_the_first_failure(agent):
    poll_ndrs(agent)
    for id in [agent.start(n)[0] for n in (ndr(1), ndr(3))]:
        agent.tms.fail_with = [TMSUnavailable("x")]
        agent.handle(id, "tomorrow morning")
        agent.handle(id, "yes")
    agent.tms.fail_with = [TMSUnavailable("x"), TMSUnavailable("x")]
    agent.retry_pending()
    assert len(agent.tms.fail_with) == 1
    agent.tms.fail_with = []
    agent.retry_pending()
    assert agent.db.pending_writes() == []


# ---- quick replies ----

@pytest.mark.parametrize("language", ["en", "hinglish", "hi", "ta"])
def test_quick_replies_lead_to_a_booking(db, language):  # noqa: F811
    chat = Chat(db, "COD_NOT_READY", language)
    assert chat.agent.quick_replies(chat.id) == [QUICK[language]["pay"], QUICK[language]["later"]]
    chat.say(QUICK[language]["later"])
    slots = chat.agent.quick_replies(chat.id)
    assert len(slots) == 3 and slots[0].startswith("26 Dec, ")
    chat.say(slots[2])
    chat.say(chat.agent.quick_replies(chat.id)[0])
    assert chat.writes == [("reattempt", {"date": "2026-12-26", "slot": "evening"})]
    assert chat.row["language"] == language and chat.agent.quick_replies(chat.id) == []


@pytest.mark.parametrize("language", ["en", "hinglish", "hi", "ta"])
@pytest.mark.parametrize("reason, word, action", [
    ("COD_NOT_READY", "pay", "payment-mode"), ("CUSTOMER_REFUSED", "return", "rto")])
def test_quick_replies_are_understood(db, language, reason, word, action):  # noqa: F811
    chat = Chat(db, reason, language)
    chat.say(QUICK[language][word])
    assert chat.row["details"]["pending"]["action"] == action
    chat.say(QUICK[language]["no"])
    assert "pending" not in chat.row["details"] and chat.writes == []


def test_wanting_a_refused_parcel_asks_for_a_slot():
    for language in QUICK:
        assert understand_by_rules(QUICK[language]["want"], FRIDAY.date()).intent == "new_slot"


# ---- web ----

def test_demo_chat_from_start_to_booking(web, agent):
    url = web.post("/api/demo", json={"reason": "CUSTOMER_NOT_REACHABLE", "language": "hinglish"}).json()["url"]
    assert web.get(url).status_code == 200
    api = url.replace("/chat/", "/api/chats/")
    first = web.get(api).json()
    assert first["brand"] == "Plum" and first["messages"][0]["text"].startswith("Namaste")
    for text in ("kal subah", "haan"):
        assert web.post(api + "/messages", json={"text": text}).status_code == 200
    new = web.get(api, params={"after": first["messages"][-1]["id"]}).json()["messages"]
    assert [m["sender"] for m in new] == ["customer", "bot", "customer", "bot"]
    assert list(agent.tms.saved.values()) == [("reattempt", {"date": "2026-12-26", "slot": "morning"})]


def test_demo_picks_the_chosen_problem_and_runs_out(web):
    body = {"reason": "ADDRESS_ISSUE", "language": "en"}
    assert web.post("/api/demo", json=body).status_code == 200
    assert web.post("/api/demo", json=body).status_code == 404


def test_unknown_and_eval_chats_are_hidden(web, agent):
    id, _ = Agent(agent.db, agent.tms, is_test=True).start(ndr(9))
    for chat in (id, "nope"):
        assert web.get(f"/chat/{chat}").status_code == 404
        assert web.get(f"/api/chats/{chat}").status_code == 404
        assert web.post(f"/api/chats/{chat}/messages", json={"text": "hi"}).status_code == 404


def test_chat_api_shows_no_customer_details(web, agent):
    id, _ = agent.start(ndr(1))
    assert "9000000001" not in web.get(f"/api/chats/{id}").text
    assert web.post(f"/api/chats/{id}/messages", json={"text": "x" * 1001}).status_code == 422
