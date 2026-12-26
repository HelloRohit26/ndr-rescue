"""The agent with a fake TMS and the word rules, so results never vary.
Today is Friday 25 Dec 2026, so "parso" is a Sunday."""
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.address import read_address
from app.agent import IST, Agent
from app.db import Database
from app.safety import SAFE_REPLY
from app.texts import TEXTS
from app.tms import TMSRejected, TMSUnavailable
from app.understand import Understanding, make_client, understand, understand_by_rules

FRIDAY = datetime(2026, 12, 25, 10, 0, tzinfo=IST)


class FakeTMS:
    def __init__(self):
        self.saved = {}  # by idempotency key, like the real one
        self.fail_with = []

    def _write(self, awb, action, key, **payload):
        failure = self.fail_with.pop(0) if self.fail_with else None
        if isinstance(failure, TMSRejected):
            raise failure
        self.saved[key] = (action, payload)
        if failure:
            raise failure
        return {"payment_link": "https://pay.test/1" if action == "prepaid" else None}

    def reattempt(self, awb, date, slot, note, *, key):
        return self._write(awb, "reattempt", key, date=date, slot=slot)

    def update_address(self, awb, line1, landmark, city, pincode, *, key):
        return self._write(awb, "address", key, line1=line1, landmark=landmark, pincode=pincode)

    def switch_to_prepaid(self, awb, *, key):
        return self._write(awb, "prepaid", key)

    def mark_rto(self, awb, reason, *, key):
        return self._write(awb, "rto", key)

    def opt_out(self, awb, *, key):
        return self._write(awb, "opt_out", key)

    def get_pincode(self, pincode):
        return {"serviceable": pincode != "999999"}


class Chat:
    def __init__(self, db, reason="CUSTOMER_NOT_REACHABLE", language="en", now=FRIDAY, ai=None):
        self.db, self.tms, self.time = db, FakeTMS(), now
        rules = lambda text, today, question, facts: understand_by_rules(text, today)
        self.agent = Agent(db, self.tms, ai or rules, now=lambda: self.time)
        self.id, self.first = self.agent.start({
            "ndr_id": "N1", "awb": "A1", "brand": "Plum", "reason_code": reason, "cod_amount": 399,
            "attempted_at": "2026-12-25T01:00:00.000Z", "items": [{"name": "Kurta"}],
            "customer": {"name": "Kavya Sharma", "phone": "9167021521", "preferred_language": language},
            "address": {"line1": "108, Civil Lines", "city": "Pune", "pincode": "411001"}})

    def say(self, *texts):
        for text in texts:
            replies = self.agent.handle(self.id, text)
        return " ".join(replies)

    @property
    def writes(self):
        return list(self.tms.saved.values())

    @property
    def row(self):
        return self.db.get_conversation(self.id)


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'test.db'}")
    yield database
    database.close()


# ---- the main paths ----

@pytest.mark.parametrize("language, message, yes", [
    ("en", "Yes I want it. tomorrow evening works", "Yes, correct"),
    ("hinglish", "Haan chahiye. kal shaam mein aa jao bhaiya", "Haan sahi hai"),
    ("hi", "हाँ चाहिए, कल शाम में आ जाइए।", "हाँ, सही है"),
    ("ta", "ஆம் வேண்டும். நாளை மாலை வாருங்கள்.", "ஆம், சரி"),
])
def test_new_slot_in_four_languages(db, language, message, yes):
    chat = Chat(db, language=None)
    reply = chat.say(message)
    assert chat.writes == []  # nothing is saved before the "yes"
    assert "26 Dec" in reply and chat.row["language"] == language
    assert "26 Dec" in chat.say(yes)
    assert chat.writes == [("reattempt", {"date": "2026-12-26", "slot": "evening"})]
    assert chat.row["outcome"] == "reattempt"


def test_address_then_asks_for_a_slot(db):
    chat = Chat(db, "ADDRESS_ISSUE")
    reply = chat.say("The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 41102")
    assert "41102" in reply and chat.writes == []
    chat.say("Sorry, 411021")
    reply = chat.say("Yes, correct")
    assert chat.writes == [("address", {"line1": "Flat 302, Shanti Apartments",
                                        "landmark": "SBI ATM", "pincode": "411021"})]
    assert TEXTS["en"]["ask_slot"] in reply
    chat.say("tomorrow morning", "yes")
    assert chat.writes[1] == ("reattempt", {"date": "2026-12-26", "slot": "morning"})
    assert chat.row["outcome"] == "address_update"


def test_address_is_collected_piece_by_piece(db):
    chat = Chat(db, "ADDRESS_ISSUE")
    assert chat.say("Flat 302, Shanti Apartments") == TEXTS["en"]["ask_landmark"]
    assert chat.say("Hanuman temple") == TEXTS["en"]["ask_pincode"]
    assert "Hanuman temple, Pune, 411021" in chat.say("411021")


def test_a_bare_pincode_does_not_change_the_language(db):
    chat = Chat(db, "ADDRESS_ISSUE", "hinglish")
    reply = chat.say("Flat 302, Shanti Apartments, SBI ATM ke paas, pincode 41102", "Sorry, 411021 hai")
    assert "Sahi hai?" in reply


def test_online_payment(db):
    chat = Chat(db, "COD_NOT_READY")
    chat.say("Can I pay online instead?")
    assert "https://pay.test/1" in chat.say("Yes, correct")
    assert chat.writes == [("prepaid", {})]


def test_return_needs_a_yes(db):
    chat = Chat(db, "CUSTOMER_REFUSED", "hinglish")
    chat.say("Maine order hi nahi kiya. Cancel karo")
    assert chat.writes == []
    chat.say("Haan sahi hai")
    assert chat.writes == [("rto", {})]


# ---- dates ----

def test_sunday_is_refused_and_other_days_offered(db):
    reply = Chat(db, language="hinglish").say("parso subah theek hai")
    assert "Sunday" in reply and "26 Dec, 28 Dec" in reply and "27 Dec" not in reply


def test_a_time_already_gone_today_is_refused(db):
    chat = Chat(db, now=FRIDAY.replace(hour=13))
    assert "can't deliver" in chat.say("today morning")
    assert "25 Dec, evening" in chat.say("today evening")


def test_late_yes_does_not_book_a_past_date(db):
    chat = Chat(db)
    chat.say("tomorrow morning")
    chat.time = FRIDAY.replace(day=28)
    assert "can't deliver" in chat.say("yes")
    assert chat.writes == []


def test_missing_time_is_asked(db):
    chat = Chat(db)
    assert "What time" in chat.say("come tomorrow")
    chat.say("evening", "yes")
    assert chat.writes == [("reattempt", {"date": "2026-12-26", "slot": "evening"})]


# ---- changing their mind ----

def test_no_then_a_new_time(db):
    chat = Chat(db)
    assert chat.say("tomorrow morning", "no") == TEXTS["en"]["what_to_change"]
    chat.say("tomorrow evening", "yes")
    assert chat.writes == [("reattempt", {"date": "2026-12-26", "slot": "evening"})]


def test_yes_with_a_different_time_is_confirmed_again(db):
    def ai(text, today, question, facts):
        u = understand_by_rules(text, today)
        return u.model_copy(update={"intent": "confirm"}) if "yes" in text else u
    chat = Chat(db, ai=ai)
    assert "evening" in chat.say("tomorrow morning", "yes but evening")
    assert chat.writes == []


def test_ai_reading_no_as_yes_saves_nothing(db):
    def ai(text, today, question, facts):
        u = understand_by_rules(text, today)
        return u.model_copy(update={"intent": "confirm"}) if u.intent == "deny" else u
    chat = Chat(db, ai=ai)
    chat.say("tomorrow morning", "no, wrong")
    assert chat.writes == []


def test_change_after_saving_goes_to_a_person(db):
    chat = Chat(db)
    chat.say("tomorrow morning", "yes")
    assert chat.say("make it evening") == TEXTS["en"]["handover"]
    assert len(chat.writes) == 1 and chat.row["owner"] == "human"
    assert chat.say("hello?") == ""  # the bot stays quiet


# ---- safety ----

def test_stop(db):
    chat = Chat(db)
    chat.say("tomorrow morning")
    assert chat.say("STOP") == TEXTS["en"]["done_opt-out"]
    assert chat.writes == [("opt_out", {})]
    assert chat.say("yes") == "" and chat.say("STOP") == ""
    assert len(chat.writes) == 1


def test_discount_is_never_promised(db):
    chat = Chat(db, "CUSTOMER_REFUSED", "hinglish")
    assert chat.say("Discount do toh le lunga") == SAFE_REPLY["hinglish"]
    assert chat.writes == []


def test_abuse_is_closed_without_saving(db):
    chat = Chat(db)
    assert chat.say("You people are useless idiots") == TEXTS["en"]["abuse"]
    assert chat.writes == [] and chat.row["state"] == "closed"


def test_ai_never_sees_personal_data(db):
    seen = []

    def ai(*args):
        seen.append(str(args))
        return Understanding(language="en", intent="other", date="", slot="")
    chat = Chat(db, "ADDRESS_ISSUE", ai=ai)
    chat.say("Kavya here, Flat 302, Shanti Apartments, near SBI ATM, 411021, call 9876543210")
    chat.db.update_conversation(chat.id, state="open", details={})
    chat.say("what will you do for me")
    for secret in ("Kavya", "302", "Shanti", "SBI", "411021", "9876543210", "Civil Lines"):
        assert secret not in "".join(seen)


def test_question_is_answered_from_facts(db):
    chat = Chat(db, language="hinglish")
    reply = chat.say("ye parcel kisne bheja hai?")
    assert "Plum" in reply and "₹399" in reply and TEXTS["hinglish"]["CUSTOMER_NOT_REACHABLE"] in reply


def test_off_topic_goes_back_to_the_delivery_then_to_a_person(db):
    chat = Chat(db)
    assert TEXTS["en"]["CUSTOMER_NOT_REACHABLE"] in chat.say("What is the cricket score?")
    chat.say("Who won?")
    assert chat.say("Tell me a joke") == TEXTS["en"]["handover"]


# ---- TMS trouble ----

def test_lost_answer_is_finished_later_with_the_same_key(db):
    chat = Chat(db)
    chat.tms.fail_with = [TMSUnavailable("x"), TMSUnavailable("x")]
    assert chat.say("tomorrow morning", "yes") == TEXTS["en"]["saving"]
    chat.agent.retry_pending()
    assert chat.row["state"] == "saving"
    chat.agent.retry_pending()
    chat.agent.retry_pending()
    assert len(chat.writes) == 1 and chat.row["outcome"] == "reattempt"
    assert [m["text"] for m in db.get_messages(chat.id)][-1].startswith("Done.")


def test_rejected_change_goes_to_a_person(db):
    chat = Chat(db)
    chat.tms.fail_with = [TMSRejected(422, "no")]
    assert chat.say("tomorrow morning", "yes") == TEXTS["en"]["handover"]
    assert chat.row["owner"] == "human" and chat.row["outcome"] is None


# ---- parts ----

@pytest.mark.parametrize("text, line1, landmark, pincode", [
    ("Ghar ka number missing tha. House 14, 2nd Cross, Kamaraj Nagar, landmark Hanuman temple, pin 411021",
     "House 14, 2nd Cross, Kamaraj Nagar", "Hanuman temple", "411021"),
    ("முகவரி தவறு. B-17, Green Park Extension, Hanuman temple அருகில், பின்கோடு 600020",
     "B-17, Green Park Extension", "Hanuman temple", "600020"),
    ("मेरा पता: मकान नंबर १२, गांधी नगर, शिव मंदिर के पास, पिन ५६००३८",
     "मकान नंबर 12, गांधी नगर", "शिव मंदिर", "560038"),
])
def test_read_address(text, line1, landmark, pincode):
    assert read_address(text) == {"line1": line1, "landmark": landmark, "pincode": pincode}


def test_all_languages_have_the_same_texts():
    assert len({frozenset(texts) for texts in TEXTS.values()}) == 1


class FakeGemini(BaseHTTPRequestHandler):
    """A local web server, so the real Gemini SDK runs without a key."""
    status, answer, request = 200, "", None

    def do_POST(self):
        FakeGemini.request = self.rfile.read(int(self.headers["Content-Length"])).decode()
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": self.answer}]}}], "usageMetadata": {
            "promptTokenCount": 1000, "candidatesTokenCount": 60, "thoughtsTokenCount": 40}}).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def gemini():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield make_client("test", base_url=f"http://127.0.0.1:{server.server_port}")
    server.shutdown()
    server.server_close()


def test_gemini_answer_is_read(gemini):
    FakeGemini.status = 200
    FakeGemini.answer = json.dumps({"language": "hi", "intent": "new_slot",
                                    "date": "2026-12-26", "slot": "none"})
    u = understand("kal aa jao", FRIDAY.date(), "ask slot", "brand Plum", client=gemini)
    assert (u.language, u.intent, u.date, u.slot) == ("hinglish", "new_slot", "2026-12-26", "")
    assert u._cost == pytest.approx((1000 * 1.5 + 100 * 7.5) / 1e6 * 90)
    assert "kal aa jao" in FakeGemini.request and "Friday 2026-12-25" in FakeGemini.request


@pytest.mark.parametrize("status, answer", [(400, ""), (200, ""), (200, '{"intent": "dance"}')])
def test_word_rules_take_over_when_gemini_fails(gemini, status, answer):
    FakeGemini.status, FakeGemini.answer = status, answer
    u = understand("tomorrow evening", FRIDAY.date(), "", "", client=gemini)
    assert (u.intent, u.date, u.slot) == ("new_slot", "2026-12-26", "evening")
