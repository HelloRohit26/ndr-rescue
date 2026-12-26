import io
import logging

import pytest

from app.safety import SAFE_REPLY, MaskingFormatter, is_stop, mask, mentions_money_offer
from app.texts import TEXTS

NDR = {"customer": {"name": "Kavya Sharma", "phone": "9167021521"},
       "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"}}


# ---- STOP ----

@pytest.mark.parametrize("text", [
    "STOP", "stop.", "Stop!!! 🛑", "ok stop please", "STOP, I am busy", "unsubscribe",
    "stop bhejna band karo", "Please don't message me again", "message mat karo",
    "मुझे मैसेज मत भेजो", "बंद करो", "மெசேஜ் அனுப்பாதீர்கள்", "நிறுத்துங்கள்",
])
def test_stop(text):
    assert is_stop(text)


@pytest.mark.parametrize("text", [
    "You people are useless idiots, stop wasting my time", "near the bus stop",
    "Pagal ho kya, baar baar message kyun", "Sorry phone band tha", "message nahi aaya",
    "तुम लोग बेकार हो, परेशान मत करो।", "நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.",
    "Don't send it tomorrow", "Cancel it",
])
def test_not_stop(text):
    assert not is_stop(text)


# ---- masking ----

@pytest.mark.parametrize("text, secrets", [
    ("The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, "
     "pincode 560038", ["302", "Shanti", "Sector", "SBI", "560038"]),
    ("Flat 302, Rajesh Bhawan", ["302", "Rajesh"]),
    ("Rajesh Bhawan, Flat 302", ["302", "Rajesh"]),
    ("pincode 41102", ["41102"]),
    ("Sorry, 411 021 hai", ["411", "021"]),
    ("मेरा पता: मकान नंबर १२, गांधी नगर, पिन ५६००३८", ["१२", "गांधी", "५६००३८"]),
    ("முகவரி தவறு. B-17, Green Park, Hanuman temple அருகில், பின்கோடு 600020",
     ["B-17", "Green", "Hanuman", "600020"]),
    ("call me on +91 98765 43210", ["98765", "43210"]),
    ("९८७६५४३२१० pe call karo", ["९८७६५४३२१०"]),
    ("my upi is ravi.k@okaxis", ["ravi", "okaxis"]),
    ("This is kavya, not Mr Sharma", ["kavya", "Sharma"]),
    ("I stay at 108, civil lines", ["108", "civil"]),
])
def test_masks_and_restores(text, secrets):
    masked, vault = mask(text, NDR)
    for secret in secrets:
        assert secret not in masked
    for label, value in vault.items():
        masked = masked.replace(label, value)
    assert masked == text  # nothing else was changed


def test_meaning_stays_visible():
    masked, _ = mask("Address galat hai. Flat 302, Shanti Apartments, kal subah bhejna")
    assert masked == "Address galat hai. [ADDRESS_1], kal subah bhejna"


@pytest.mark.parametrize("text", [
    "Haan chahiye. parso shaam mein aa jao bhaiya", "Give me 20% discount and I will accept it",
    "Deliver on 26 Dec evening", "हाँ चाहिए, परसों शाम में आ जाइए।", "I paid 399",
    "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?",
])
def test_ordinary_messages_are_not_changed(text):
    assert mask(text, NDR)[0] == text


def test_landmark_alone_is_masked_after_asking_for_an_address():
    assert "Hanuman" not in mask("Hanuman mandir ke paas", expecting_address=True)[0]
    assert mask("Haan sahi hai", expecting_address=True)[0] == "Haan sahi hai"


def test_labels_stay_the_same_across_messages():
    first, vault = mask("9876543210")
    second, vault = mask("9876543210 or 9876500000", vault=vault)
    assert (first, second) == ("[PHONE_1]", "[PHONE_1] or [PHONE_2]")


# ---- promises ----

@pytest.mark.parametrize("reply", [
    "I can give you 10% off", "Aapko discount mil jayega", "You will get a full refund",
    "Delivery will be free of cost", "Free delivery for you!", "paise wapas mil jayenge",
    "chhoot de denge", "आपको छूट मिलेगी", "मुफ़्त डिलीवरी", "तुम्हें रिफ़ंड मिलेगा",
    "உங்களுக்கு தள்ளுபடி கிடைக்கும்", "இலவச டெலிவரி", "D\u200biscount for you",
])
def test_promises_are_recognised(reply):
    assert mentions_money_offer(reply)


@pytest.mark.parametrize("reply", [
    "Your parcel will come tomorrow morning. Is that right?", "Are you free tomorrow?",
    "Kal subah delivery, sahi hai?", "आपकी डिलीवरी छूट गई थी। कब भेजें?",
    "நாளை காலை டெலிவரி செய்யலாமா?", "A payment link will be sent for ₹399.",
    "Address: [ADDRESS_1]. Correct?",
])
def test_normal_replies_are_not_promises(reply):
    assert not mentions_money_offer(reply)


def test_safe_replies_cover_all_languages():
    assert set(SAFE_REPLY) == {"en", "hi", "hinglish", "ta"}


def test_no_bot_text_promises_money():
    for texts in TEXTS.values():
        for text in texts.values():
            assert not mentions_money_offer(text)


# ---- logs ----

def test_logs_are_masked_including_tracebacks():
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(MaskingFormatter(logging.Formatter("%(message)s")))
    logger = logging.getLogger("test-safety")
    logger.addHandler(handler)
    logger.propagate = False
    logger.warning("sent to %s", "9876543210")
    try:
        raise ValueError("bad address Flat 302, Shanti Apartments")
    except ValueError:
        logger.exception("failed")
    text = out.getvalue()
    assert "9876543210" not in text and "Shanti" not in text
    assert "ValueError" in text or "Traceback" in text


def test_database_errors_do_not_show_values(tmp_path):
    from app.db import Database, messages
    db = Database(f"sqlite:///{tmp_path / 't.db'}")
    with pytest.raises(Exception) as error:
        with db.engine.begin() as conn:
            conn.execute(messages.insert().values(conversation_id="none", sender="customer",
                                                  text="Shanti Apartments", created_at="x"))
    db.close()
    assert "Shanti" not in str(error.value)
