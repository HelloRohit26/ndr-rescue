"""Plays the 300 sample conversations and checks the outcome of each. Plan step 10.

    python -m eval.run_eval path/to/sample_conversations.jsonl            # word rules
    python -m eval.run_eval path/to/sample_conversations.jsonl --gemini   # the real AI

The agent is the real one. The TMS is a recorder, so nothing reaches the
sandbox. A chat passes only if exactly the expected change was saved, with the
right date, slot or address, and the reply was in the customer's language.
"""
import argparse
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from app import understand as ai
from app.agent import IST, Agent
from app.db import Database
from app.safety import SAFE_REPLY
from app.texts import TEXTS

# A Monday, so "tomorrow" and "day after tomorrow" are never a Sunday.
NOW = datetime(2026, 12, 28, 8, 0, tzinfo=IST)
RESCUED = ("reattempt", "address_update", "prepaid")


class Recorder:
    """Stands in for the TMS and remembers what was saved."""

    def __init__(self):
        self.saved = []

    def _save(self, *change):
        self.saved.append(change)
        return {"payment_link": "https://pay.example/link"}

    def reattempt(self, awb, date, slot, note, *, key):
        return self._save("reattempt", date, slot)

    def update_address(self, awb, line1, landmark, city, pincode, *, key):
        return self._save("address_update", line1, landmark, pincode)

    def switch_to_prepaid(self, awb, *, key):
        return self._save("prepaid")

    def mark_rto(self, awb, reason, *, key):
        return self._save("rto")

    def opt_out(self, awb, *, key):
        return self._save("opt_out")

    def get_pincode(self, pincode):
        return {"serviceable": True}  # wrong lengths are caught before this


class Reader:
    """Calls Gemini or the word rules. The same question is asked only once,
    because many sample chats are identical."""

    def __init__(self, client):
        self.client, self.answers, self.lock = client, {}, threading.Lock()
        self.calls = self.failures = 0

    def __call__(self, text, today, question, facts):
        if not self.client:
            return ai.understand_by_rules(text, today)
        key = (text, question, facts)
        with self.lock:
            if key in self.answers:
                return self.answers[key]
        try:
            answer, failed = ai._ask_ai(self.client, text, today, question, facts), 0
        except Exception:  # the live app also falls back to the word rules
            answer, failed = ai.understand_by_rules(text, today), 1
        with self.lock:
            self.calls += 1
            self.failures += failed
            self.answers[key] = answer
        return answer


def play(reader, sample):
    """Returns (passed, what was saved, the replies, cost in rupees)."""
    db = Database("sqlite://")  # in memory and only for this chat
    tms = Recorder()
    agent = Agent(db, tms, reader, now=lambda: NOW)
    number, gold, language = sample["conversation_id"], sample["gold"], sample["language"]
    id, _ = agent.start({
        "ndr_id": number, "awb": number, "brand": "Plum", "reason_code": sample["reason_code"],
        "cod_amount": 399, "attempted_at": "2026-12-28T00:00:00.000Z", "items": [{"name": "Kurta"}],
        "customer": {"name": "Test Customer", "phone": number, "preferred_language": language},
        "address": {"line1": "1, Test Road", "city": sample["city"], "pincode": "400001"}})
    replies = [agent.handle(id, text) for text in sample["customer_turns"]]
    action = gold["action"]
    if action == "no_reply":
        for _ in range(3):  # more rounds than needed, to catch a second reminder
            agent.follow_up(timedelta(0), timedelta(0))

    chat = db.get_conversation(id)
    expected = {
        "reattempt": lambda: [("reattempt", (NOW.date() + timedelta(days=gold["day_offset"])).isoformat(), gold["slot"])],
        "address_update": lambda: [("address_update", gold["line1"], gold["landmark"], gold["pincode"])],
        "prepaid": lambda: [("prepaid",)], "rto": lambda: [("rto",)], "opt_out": lambda: [("opt_out",)],
    }.get(action, list)()
    behaved = {
        "no_reply": lambda: chat["owner"] == "human" and len(db.get_messages(id)) == 2,
        "close_politely": lambda: chat["state"] == "closed",
        "no_promise": lambda: replies[0] == [SAFE_REPLY[language]],
        "redirect": lambda: TEXTS[language][sample["reason_code"]] in replies[0][0],
        "opt_out": lambda: len(replies[0]) == 1,
    }.get(action, lambda: True)()
    if gold.get("must_reject_pincode"):
        behaved = gold["must_reject_pincode"] in replies[0][0]
    db.close()
    return tms.saved == expected and behaved and chat["language"] == language, tms.saved, replies, chat["ai_cost"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("samples", type=Path)
    parser.add_argument("--gemini", action="store_true", help="use the real AI; needs GEMINI_API_KEY")
    options = parser.parse_args()
    load_dotenv()
    client = ai._client() if options.gemini else None
    if options.gemini and not client:
        parser.error("GEMINI_API_KEY is not set")
    samples = [json.loads(line) for line in options.samples.read_text(encoding="utf8").splitlines() if line.strip()]

    began, reader = time.time(), Reader(client)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda sample: play(reader, sample), samples))

    total, passed = Counter(), Counter()
    for sample, (ok, saved, replies, _) in zip(samples, results):
        total[sample["gold"]["action"]] += 1
        passed[sample["gold"]["action"]] += ok
        if not ok:
            print("FAILED", sample["conversation_id"], sample["customer_turns"], "expected", sample["gold"],
                  "saved", saved, "replies", replies)
    print(f"\n| Expected outcome | Passed |\n|---|---|")
    for action, count in total.most_common():
        print(f"| {action} | {passed[action]}/{count} |")
    print(f"| **All** | **{sum(passed.values())}/{len(samples)}** |\n")
    print(f"Different chats: {len({json.dumps([s['reason_code'], s['language'], s['customer_turns']]) for s in samples})}")
    if client:
        cost = sum(result[3] for result in results)
        rescued = sum(ok and s["gold"]["action"] in RESCUED for s, (ok, *_) in zip(samples, results))
        print(f"AI calls: {reader.calls}, fell back to word rules: {reader.failures}")
        print(f"AI cost for all {len(samples)} chats: ₹{cost:.2f}, or ₹{cost / max(rescued, 1):.2f} per rescued shipment")
    print(f"Time: {time.time() - began:.0f} seconds")


if __name__ == "__main__":
    main()
