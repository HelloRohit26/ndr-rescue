"""Conversation agent: understand, collect, confirm, write back. Plan step 6.

The AI (understand.py) says what the customer means. This file decides what to
do, and nothing is saved in the TMS until the customer has said yes to it.
"""
import logging
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from app.address import read_address
from app.db import OptedOut, now as utc_now
from app.safety import SAFE_REPLY, is_stop, mask
from app.texts import QUICK, SLOTS, say
from app.tms import TMSRejected, TMSUnavailable
from app.understand import is_denial, parse_date, script_language, understand

log = logging.getLogger("ndr.agent")

IST = timezone(timedelta(hours=5, minutes=30))
SLOT_START = {"morning": 9, "afternoon": 12, "evening": 16}  # hour, for deliveries today
MAX_MISSES = 3  # messages in a row we can't use before a person takes over

EVENTS = {"reattempt": "REATTEMPT_SCHEDULED", "address": "ADDRESS_UPDATED",
          "payment-mode": "SWITCHED_TO_PREPAID", "rto": "RTO_CONFIRMED",
          "opt-out": "OPT_OUT_SAVED_IN_TMS"}
OUTCOMES = {"reattempt": "reattempt", "address": "address_update", "payment-mode": "prepaid",
            "rto": "rto", "opt-out": "opt_out"}

# One message at a time per conversation, so a double tap on "yes" is safe.
_locks = defaultdict(threading.Lock)


class Agent:
    def __init__(self, db, tms, understand=understand, now=lambda: datetime.now(IST), is_test=False):
        self.db = db
        self.tms = tms
        self.understand = understand
        self.now = now
        self.is_test = is_test

    # ---- called from outside ----

    def start(self, ndr, customer_key=None):
        """Start the chat for an NDR. Returns (conversation id, bot messages)."""
        conversation, created = self.db.start_conversation(ndr, customer_key, self.is_test)
        id = conversation["id"]
        if created:
            languages = [conversation["language"]] if conversation["language"] else ["en", "hinglish"]
            items = ", ".join(item["name"] for item in ndr["items"])
            text = "\n\n".join("\n\n".join([
                say(language, "hello", brand=ndr["brand"], items=items),
                say(language, ndr["reason_code"]),
                say(language, "stop_hint"),
            ]) for language in languages)
            if ndr["reason_code"] == "ADDRESS_ISSUE":
                self.db.update_conversation(id, state="need_address")
            self._send(id, text, [])
            if self.db.is_opted_out(conversation["customer_key"]):
                self.db.update_conversation(id, state="opted_out")  # they said STOP earlier
        return id, [m["text"] for m in self.db.get_messages(id) if m["sender"] == "bot"]

    def handle(self, id, text):
        """Process one customer message. Returns the bot's replies."""
        with _locks[id]:
            replies = []
            self._handle(id, text, replies)
            return replies

    def quick_replies(self, id):
        """Answers the customer can tap, for the question that is open now."""
        chat = self.db.get_conversation(id)
        if chat["owner"] == "human" or chat["state"] in ("resolved", "closed", "saving", "opted_out"):
            return []
        language = chat["language"] or "en"
        words, slots = QUICK[language], list(SLOTS[language].values())
        if chat["state"] == "confirming":
            return [words["yes"], words["no"]]
        question = (chat["details"].get("question") or [chat["ndr"]["reason_code"]])[0]
        if question == "COD_NOT_READY":
            return [words["pay"], words["later"]]
        if question == "CUSTOMER_REFUSED":
            return [words["want"], words["return"]]
        if question == "ask_time":
            return slots
        if question == "ask_day":
            return self._open_dates().split(", ")
        if question in ("ask_slot", "bad_slot", "CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"):
            today = _day(self.now().date().isoformat())
            day = next(day for day in self._open_dates().split(", ") if day != today)
            return [f"{day}, {slot}" for slot in slots]
        return []

    def follow_up(self, remind_after, hand_over_after):
        """One reminder if the customer is silent, then the team takes over.
        There is never a second reminder in the same chat."""
        for chat in self.db.silent_since(utc_now(min(remind_after, hand_over_after))):
            id = chat["id"]
            with _locks[id]:
                # Look again, because the customer may have just answered.
                reminded = chat["reminded_at"]
                cutoff = utc_now(hand_over_after if reminded else remind_after)
                chat = next((c for c in self.db.silent_since(cutoff) if c["id"] == id), None)
                if not chat:
                    continue
                if self.db.is_opted_out(chat["customer_key"]):  # said STOP in another chat
                    self.db.update_conversation(id, state="opted_out")
                elif reminded:
                    self.db.update_conversation(id, "HANDED_TO_TEAM", "no reply", owner="human")
                else:
                    self.db.update_conversation(id, "REMINDER_SENT", reminded_at=utc_now())
                    text = f"{say(self._language(id), 'reminder')} {self._repeat_question(chat)}"
                    self._send(id, text, [])

    def retry_pending(self):
        """Finish TMS writes that had no answer earlier, with the same keys."""
        for write in self.db.pending_writes(self.is_test):
            with _locks[write["conversation_id"]]:
                if any(w["key"] == write["key"] for w in self.db.pending_writes(self.is_test)):
                    if self._save(write["conversation_id"], write, [], retry=True) is False:
                        return  # the TMS is down, so leave its request limit to customers

    # ---- called by the team from the ops console ----

    def take_over(self, id):
        """The bot stays quiet from now on. Waits if it is just answering."""
        with _locks[id]:
            if self.db.get_conversation(id)["owner"] != "human":
                self.db.update_conversation(id, "TEAM_TOOK_OVER", owner="human")

    def hand_back(self, id):
        """The bot continues and asks its open question again."""
        with _locks[id]:
            chat = self.db.get_conversation(id)
            self._remember(id, misses=0, bad_pincodes=0)
            self.db.update_conversation(id, "HANDED_BACK_TO_BOT", owner="bot")
            if chat["state"] == "closed":
                self.db.update_conversation(id, state="open")
            if chat["state"] not in ("resolved", "saving", "opted_out"):
                self._send(id, self._repeat_question(chat), [])

    def open_dates(self):
        """Days on which a delivery can still be booked, as YYYY-MM-DD."""
        days = [(self.now().date() + timedelta(days=n)).isoformat() for n in range(4)]
        return [day for day in days if self._can_deliver(day, None)]

    def book(self, id, date, slot):
        """The team books a delivery it agreed with the customer. It is saved the
        same way as the bot's bookings, so a retry can't book twice.
        Returns booked, saving (the TMS did not answer) or rejected."""
        with _locks[id]:
            if not self._can_deliver(date, slot):
                raise ValueError("This time can't be booked any more.")
            chat = self.db.get_conversation(id)
            if any(e["type"] == "REATTEMPT_SCHEDULED" for e in self.db.timeline(chat["awb"])):
                raise ValueError("A delivery is already booked, and a second one could send the courier twice.")
            write = self.db.begin_write(id, "reattempt", {"date": date, "slot": slot, "note": "Booked by the team"})
            self._save(id, write, [])
            if any(w["key"] == write["key"] for w in self.db.pending_writes(chat["is_test"])):
                return "saving"
            types = [e["type"] for e in self.db.timeline(chat["awb"])]
            return "booked" if "REATTEMPT_SCHEDULED" in types else "rejected"

    def mark_done(self, id):
        """The team has finished. If the customer writes again, the bot answers."""
        with _locks[id]:
            chat = self.db.get_conversation(id)
            state = "resolved" if chat["outcome"] else "closed"
            self.db.update_conversation(id, "CLOSED_BY_TEAM", owner="bot", state=state)

    # ---- one message ----

    def _handle(self, id, text, replies):
        self.db.add_message(id, "customer", text)
        chat = self.db.get_conversation(id)
        if is_stop(text):
            return self._stop(id, replies)
        if chat["owner"] == "human" or self.db.is_opted_out(chat["customer_key"]):
            return
        if chat["state"] == "saving":
            for write in self.db.pending_writes(self.is_test):
                if write["conversation_id"] == id:
                    return self._save(id, write, replies)

        # Personal data is hidden before the AI sees the message.
        details = chat["details"]
        masked, vault = mask(text, chat["ndr"], expecting_address=chat["state"] == "need_address")
        u = self.understand(masked, self.now().date(), self._question(chat), self._facts(chat["ndr"]))
        if u._cost:
            self.db.add_ai_cost(id, u._cost)
        self._set_language(chat, u, text, masked)
        intent = u.intent
        gave_address = any(label.startswith("[ADDRESS") for label in vault)

        if intent == "opt_out":
            return self._stop(id, replies)
        if intent == "wants_money_off":
            return self._send(id, SAFE_REPLY[self._language(id)], replies)
        if intent == "abuse":
            if chat["state"] != "resolved":
                self.db.update_conversation(id, "CLOSED_POLITELY", state="closed")
            return self._say(id, replies, "abuse")
        if intent == "human":
            return self._hand_over(id, replies, "customer asked")
        if intent == "question" and not gave_address and chat["state"] != "resolved":
            return self._answer(id, chat, replies)
        if chat["state"] == "resolved":
            # Booking again could send the courier twice, so a person decides.
            if gave_address or u.date or u.slot or intent in (
                    "new_slot", "fix_address", "pay_online", "refuse_order", "deny"):
                return self._hand_over(id, replies, "change after saving")
            return self._say(id, replies, "already_done")

        # A clear "no" always wins over an AI that read it as "yes".
        if intent == "confirm" and is_denial(masked):
            intent = "deny"

        pending = details.get("pending")
        if pending and intent == "confirm" and not gave_address and not self._changes(pending, u):
            return self._confirmed(id, pending, replies)
        if intent == "refuse_order":
            return self._ask_confirm(id, replies, "rto", {"reason": "Customer does not want the order"})
        if gave_address or intent == "fix_address" or (
                chat["state"] == "need_address" and details.get("asked") == "landmark"
                and intent in ("other", "deny")):
            return self._address(id, chat, text, u, replies)
        if intent == "pay_online":
            self._remember(id, date=u.date, slot=u.slot)
            return self._ask_confirm(id, replies, "payment-mode", {"mode": "prepaid"})
        if intent == "new_slot" or u.date or u.slot:
            return self._slot(id, u.date, u.slot, replies)
        if intent == "confirm" and not pending and chat["state"] == "open":
            return self._slot(id, "", "", replies)  # "yes, I want it"
        if intent == "deny" and pending:
            self._remember(id, pending=None, date="", slot="")
            return self._say(id, replies, "what_to_change")
        self._not_understood(id, chat, replies)

    # ---- collecting details ----

    def _slot(self, id, date, slot, replies):
        details = self._remember(id, date=date, slot=slot, misses=0)
        date, slot = details.get("date"), details.get("slot")
        if not date and not slot:
            return self._ask(id, replies, "need_slot", "ask_slot")
        if date and not self._can_deliver(date, slot):
            self._remember(id, date=None, slot=None, pending=None)
            return self._ask(id, replies, "need_slot", "bad_slot", dates=self._open_dates())
        if not date:
            return self._ask(id, replies, "need_slot", "ask_day", dates=self._open_dates())
        if not slot:
            return self._ask(id, replies, "need_slot", "ask_time", date=_day(date))
        self._ask_confirm(id, replies, "reattempt", {"date": date, "slot": slot, "note": ""})

    def _address(self, id, chat, text, u, replies):
        old = chat["details"]
        found = read_address(text, old.get("asked"), bool(old.get("line1")))
        misses = 0 if found else old.get("misses", 0) + 1
        details = self._remember(id, date=u.date, slot=u.slot, misses=misses, asked=None,
                                 pending=None, **found)
        if misses >= MAX_MISSES:
            return self._hand_over(id, replies, "address not clear")
        pincode = details.get("pincode")
        if pincode and not self._serves(pincode):
            tries = details.get("bad_pincodes", 0) + 1
            self._remember(id, pincode=None, bad_pincodes=tries, asked="pincode")
            if tries >= MAX_MISSES:
                return self._hand_over(id, replies, "pincode not served")
            return self._ask(id, replies, "need_address", "bad_pincode", pincode=pincode)
        for part in ("line1", "landmark", "pincode"):
            # An empty landmark is fine once we have asked for it.
            if details.get(part) is None:
                self._remember(id, asked=part)
                return self._ask(id, replies, "need_address", f"ask_{part}")
        self._ask_confirm(id, replies, "address", {
            "line1": details["line1"], "landmark": details["landmark"],
            "city": chat["ndr"]["address"]["city"], "pincode": pincode})

    def _serves(self, pincode):
        if not re.fullmatch("[1-9][0-9]{5}", pincode):
            return False
        try:
            return bool(self.tms.get_pincode(pincode).get("serviceable"))
        except TMSRejected:
            return False
        except TMSUnavailable:
            return True  # the TMS checks again when the address is saved

    # ---- confirming and saving ----

    def _ask_confirm(self, id, replies, action, payload):
        self._remember(id, pending={"action": action, "payload": payload}, misses=0, asked=None)
        self._ask(id, replies, "confirming", f"confirm_{action}", **self._values(id, action, payload))

    def _confirmed(self, id, pending, replies):
        payload = pending["payload"]
        if pending["action"] == "reattempt" and not self._can_deliver(payload["date"], payload["slot"]):
            # The day passed while we waited for the "yes".
            self._remember(id, pending=None, date=None, slot=None)
            return self._ask(id, replies, "need_slot", "bad_slot", dates=self._open_dates())
        write = self.db.begin_write(id, pending["action"], payload)  # key saved first
        self._save(id, write, replies)

    def _save(self, id, write, replies, retry=False):
        action, payload, key = write["action"], write["payload"], write["key"]
        send = {"reattempt": self.tms.reattempt, "address": self.tms.update_address,
                "payment-mode": lambda awb, mode, key: self.tms.switch_to_prepaid(awb, key=key),
                "rto": self.tms.mark_rto, "opt-out": self.tms.opt_out}[action]
        try:
            result = send(write["awb"], **payload, key=key)
        except TMSUnavailable:
            if not retry and action != "opt-out":
                self._ask(id, replies, "saving", "saving")
            return False
        except TMSRejected as error:
            self.db.finish_write(key, "TMS_REJECTED", f"{action} {error.status_code}", rejected=True)
            if action != "opt-out":
                self._hand_over(id, replies, "TMS rejected the change")
            return

        outcome = self.db.get_conversation(id)["outcome"] or OUTCOMES[action]
        detail = f"{payload['date']} {payload['slot']}" if action == "reattempt" else ""
        if not self.db.finish_write(key, EVENTS[action], detail, outcome=outcome):
            return  # already finished by someone else
        if action == "opt-out":
            return  # they already have their one confirmation
        self._remember(id, pending=None)
        self._say(id, replies, f"done_{action}", link=result.get("payment_link") or "",
                  **self._values(id, action, payload))
        if action in ("address", "payment-mode"):
            # The TMS does not book a delivery by itself after these.
            self._slot(id, "", "", replies)

    def _stop(self, id, replies):
        text = say(self._language(id), "done_opt-out")
        if self.db.opt_out(id, text):
            replies.append(text)
            self._save(id, self.db.begin_write(id, "opt-out", {}), replies)

    # ---- when the bot can't help ----

    def _answer(self, id, chat, replies):
        """Fixed facts about the parcel, then the open question again."""
        ndr = chat["ndr"]
        items = ", ".join(item["name"] for item in ndr["items"])
        about = say(self._language(id), "about", brand=ndr["brand"], items=items, amount=ndr["cod_amount"])
        self._send(id, f"{about} {self._repeat_question(chat)}", replies)

    def _not_understood(self, id, chat, replies):
        misses = chat["details"].get("misses", 0) + 1
        self._remember(id, misses=misses)
        if misses >= MAX_MISSES:
            return self._hand_over(id, replies, "not understood")
        self._send(id, f"{say(self._language(id), 'not_understood')} {self._repeat_question(chat)}", replies)

    def _hand_over(self, id, replies, why):
        if self.db.get_conversation(id)["owner"] == "human":
            return  # the team already has it, so don't tell the customer again
        self.db.update_conversation(id, "HANDED_TO_TEAM", why, owner="human")
        self._say(id, replies, "handover")

    # ---- small helpers ----

    def _send(self, id, text, replies):
        try:
            self.db.add_message(id, "bot", text)
            replies.append(text)
        except OptedOut:
            log.info("message not sent, customer opted out")

    def _say(self, id, replies, name, **values):
        self._send(id, say(self._language(id), name, **values), replies)

    def _ask(self, id, replies, state, name, **values):
        """Say something that needs an answer, and remember the question."""
        self.db.update_conversation(id, state=state)
        self._remember(id, question=[name, values])
        self._say(id, replies, name, **values)

    def _remember(self, id, **changes):
        """Merge into the saved details. "" means nothing new, None clears."""
        details = dict(self.db.get_conversation(id)["details"])
        for name, value in changes.items():
            if value is None:
                details.pop(name, None)
            elif value != "" or name == "landmark":
                details[name] = value
        self.db.update_conversation(id, details=details)
        return details

    def _language(self, id):
        return self.db.get_conversation(id)["language"] or "en"

    def _set_language(self, chat, u, text, masked):
        # "ok" or a hidden address says little about the language, so keep the old one.
        visible = len(re.sub(r"\[[A-Z]+_[0-9]+\]", "", masked).split())
        enough = visible > 2 or (visible and not chat["language"])
        language = script_language(text) or (u.language if enough else None)
        if language and language != chat["language"]:
            self.db.update_conversation(chat["id"], language=language)

    def _values(self, id, action, payload):
        language = self._language(id)
        if action == "reattempt":
            return {"date": _day(payload["date"]), "slot": SLOTS[language][payload["slot"]]}
        if action == "address":
            parts = [payload["line1"], payload["landmark"], payload["city"], payload["pincode"]]
            return {"address": ", ".join(part for part in parts if part)}
        return {"amount": self.db.get_conversation(id)["ndr"]["cod_amount"]}

    def _repeat_question(self, chat):
        name, values = chat["details"].get("question") or [chat["ndr"]["reason_code"], {}]
        language = self._language(chat["id"])
        pending = chat["details"].get("pending")
        if pending:  # the slot name depends on the language, so build it again
            values = self._values(chat["id"], pending["action"], pending["payload"])
        return say(language, name, **values)

    def _question(self, chat):
        """The last question for the AI, without any address in it."""
        pending = chat["details"].get("pending")
        if pending:
            extra = pending["payload"] if pending["action"] == "reattempt" else ""
            return f"please confirm: {pending['action']} {extra}".strip()
        name = (chat["details"].get("question") or [chat["ndr"]["reason_code"]])[0]
        return name.replace("_", " ").lower()

    def _facts(self, ndr):
        items = ", ".join(item["name"] for item in ndr["items"])
        return (f"brand {ndr['brand']}, items {items}, cash on delivery ₹{ndr['cod_amount']}, "
                f"failed because {ndr['reason_code'].replace('_', ' ').lower()}")

    def _changes(self, pending, u):
        """True if a "yes" also gives a different day or time."""
        payload = pending["payload"]
        return bool(u.date and u.date != payload.get("date") or u.slot and u.slot != payload.get("slot"))

    def _can_deliver(self, date, slot):
        """Today to 3 days ahead, never on Sunday, and not a time already gone."""
        day, now = parse_date(date), self.now()
        if day is None or day.weekday() == 6 or not 0 <= (day - now.date()).days <= 3:
            return False
        return day != now.date() or now.hour < SLOT_START[slot or "evening"]

    def _open_dates(self):
        return ", ".join(_day(day) for day in self.open_dates())


def _day(date):
    return f"{parse_date(date):%d %b}".lstrip("0")
