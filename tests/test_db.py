import threading

import pytest

from app.db import Database, OptedOut, WriteInProgress
from app.tms import MAX_ATTEMPTS, TMSUnavailable
from tests.test_tms import FakeTMS, make_client


def make_ndr(number=1, phone="9000000001"):
    return {
        "ndr_id": f"NDR{number}", "awb": f"AWB{number}", "brand": "Plum",
        "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": "2026-12-25T10:00:00.000Z",
        "customer": {"name": "Test", "phone": phone, "preferred_language": None},
    }


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def db(url):
    database = Database(url)
    yield database
    database.close()


def types(db, awb="AWB1"):
    return [event["type"] for event in db.timeline(awb)]


def test_same_ndr_starts_only_one_conversation(db):
    first, created = db.start_conversation(make_ndr())
    second, created_again = db.start_conversation(make_ndr())
    assert (created, created_again) == (True, False)
    assert first == second
    assert types(db) == ["DELIVERY_FAILED", "CONVERSATION_STARTED"]


def test_data_survives_a_restart(url):
    db = Database(url)
    chat, _ = db.start_conversation(make_ndr())
    db.add_message(chat["id"], "bot", "Kab bhejein?")
    db.add_message(chat["id"], "customer", "कल सुबह")
    db.update_conversation(chat["id"], state="confirming", details={"slot": "morning"})
    db.close()

    db = Database(url)
    assert [m["text"] for m in db.get_messages(chat["id"])] == ["Kab bhejein?", "कल सुबह"]
    assert db.get_conversation(chat["id"])["details"] == {"slot": "morning"}
    db.close()


def test_timeline_has_every_step_in_order_without_message_text(db):
    chat, _ = db.start_conversation(make_ndr())
    db.add_message(chat["id"], "customer", "12 Civil Lines")
    db.update_conversation(chat["id"], event="HUMAN_TAKEOVER", owner="human")
    write = db.begin_write(chat["id"], "reattempt", {"date": "2026-12-26"})
    db.finish_write(write["key"], "REATTEMPT_SCHEDULED", "2026-12-26 morning", outcome="reattempt")
    assert types(db) == ["DELIVERY_FAILED", "CONVERSATION_STARTED", "MESSAGE_FROM_CUSTOMER",
                         "HUMAN_TAKEOVER", "REATTEMPT_SCHEDULED"]
    assert "Civil Lines" not in str(db.timeline("AWB1"))


# ---- opt-out ----

def test_stop_allows_one_confirmation_and_then_nothing(db):
    chat, _ = db.start_conversation(make_ndr())
    assert db.opt_out(chat["id"], "You will get no more messages.") is True
    assert db.opt_out(chat["id"], "You will get no more messages.") is False
    for sender in ("bot", "human"):
        with pytest.raises(OptedOut):
            db.add_message(chat["id"], sender, "Hello again")
    db.add_message(chat["id"], "customer", "ok")  # their messages are still saved
    assert [m["sender"] for m in db.get_messages(chat["id"])] == ["bot", "customer"]


def test_stop_covers_the_same_phone_but_not_others(db):
    first, _ = db.start_conversation(make_ndr(1))
    same_phone, _ = db.start_conversation(make_ndr(2))
    other, _ = db.start_conversation(make_ndr(3, phone="9000000002"))
    db.opt_out(first["id"], "Done")
    with pytest.raises(OptedOut):
        db.add_message(same_phone["id"], "bot", "Hi")
    db.add_message(other["id"], "bot", "Hi")


# ---- TMS writes ----

def test_asking_twice_gives_the_same_key(db):
    chat, _ = db.start_conversation(make_ndr())
    first = db.begin_write(chat["id"], "reattempt", {"slot": "morning"})
    assert db.begin_write(chat["id"], "reattempt", {"slot": "morning"})["key"] == first["key"]
    with pytest.raises(WriteInProgress):
        db.begin_write(chat["id"], "rto", {"reason": "refused"})


def test_same_key_even_when_asked_at_the_same_moment(db):
    chat, _ = db.start_conversation(make_ndr())
    keys, barrier = [], threading.Barrier(8)

    def work():
        barrier.wait()
        keys.append(db.begin_write(chat["id"], "rto", {})["key"])

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(keys) == 8 and len(set(keys)) == 1


def test_finishing_twice_adds_one_event(db):
    chat, _ = db.start_conversation(make_ndr())
    key = db.begin_write(chat["id"], "rto", {})["key"]
    assert db.finish_write(key, "RTO_CONFIRMED", outcome="rto") is True
    assert db.finish_write(key, "RTO_CONFIRMED", outcome="rto") is False
    assert types(db).count("RTO_CONFIRMED") == 1
    saved = db.get_conversation(chat["id"])
    assert (saved["state"], saved["outcome"]) == ("resolved", "rto")
    assert saved["resolved_at"]


def test_rejected_write_leaves_the_conversation_open(db):
    chat, _ = db.start_conversation(make_ndr())
    key = db.begin_write(chat["id"], "address", {})["key"]
    db.finish_write(key, "TMS_REJECTED", "address", rejected=True)
    assert db.get_conversation(chat["id"])["state"] == "open"
    assert db.pending_writes() == []
    assert db.begin_write(chat["id"], "address", {})["key"] != key  # a new try, a new key


def test_restart_after_a_lost_answer_still_books_once(url):
    """The whole point of saving the key first."""
    tms = FakeTMS(["lost"] * MAX_ATTEMPTS)
    client, _ = make_client(tms)

    def send(write):
        client.reattempt(write["awb"], **write["payload"], key=write["key"])

    db = Database(url)
    chat, _ = db.start_conversation(make_ndr())
    write = db.begin_write(chat["id"], "reattempt",
                           {"date": "2026-12-26", "slot": "morning", "note": ""})
    with pytest.raises(TMSUnavailable):
        send(write)
    db.close()

    db = Database(url)
    [saved] = db.pending_writes()
    send(saved)
    db.close()
    assert len(tms.bookings) == 1
