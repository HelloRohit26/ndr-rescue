"""The ops console for Dellivery's NDR desk: login, chats, takeover, metrics. Plan step 9."""
import csv
import hashlib
import hmac
import io
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.chat_api import _agent as live_agent
from app.agent import IST
from app.db import OptedOut, WriteInProgress, get_db
from app.safety import mentions_money_offer

SESSION_SECONDS = 12 * 3600
RESCUED = ("reattempt", "address_update", "prepaid")
MAX_ROWS = 200

router = APIRouter()


# ---- login ----

def _sign(text):
    """Signed with the password, so changing it signs everyone out."""
    key = hashlib.sha256(b"ops-session:" + os.environ["OPS_PASSWORD"].encode()).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def require_login(ops_session: str = Cookie("")):
    expires, _, signature = ops_session.partition(".")
    if not os.getenv("OPS_PASSWORD") or not hmac.compare_digest(signature.encode(), _sign(expires).encode()) \
            or int(expires) < time.time():
        raise HTTPException(401, "Please sign in")


class Login(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


@router.get("/ops")
def console_page():
    return FileResponse(Path(__file__).parent / "static" / "console.html")


@router.post("/api/ops/login")
def login(body: Login, request: Request, response: Response):
    password = os.getenv("OPS_PASSWORD")
    if not password:
        raise HTTPException(503, "OPS_PASSWORD is not set on the server")
    time.sleep(0.5)  # slows down password guessing
    right_name = hmac.compare_digest(body.username.encode(), (os.getenv("OPS_USERNAME") or "ops").encode())
    if not hmac.compare_digest(body.password.encode(), password.encode()) or not right_name:
        raise HTTPException(401, "Wrong username or password")
    expires = str(int(time.time()) + SESSION_SECONDS)
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie("ops_session", f"{expires}.{_sign(expires)}", max_age=SESSION_SECONDS,
                        httponly=True, samesite="strict", secure=https)
    return {"ok": True}


@router.post("/api/ops/logout")
def logout(response: Response):
    response.delete_cookie("ops_session")
    return {"ok": True}


# ---- reading ----

Status = Literal["team", "bot", "rescued", "returned", "opted_out", "closed"]
private = APIRouter(prefix="/api/ops", dependencies=[Depends(require_login)])


def status_of(chat):
    if chat["state"] == "opted_out" or chat["outcome"] == "opt_out":
        return "opted_out"
    if chat["owner"] == "human":
        return "team"
    if chat["outcome"] in RESCUED:
        return "rescued"
    if chat["outcome"] == "rto":
        return "returned"
    return "closed" if chat["state"] == "closed" else "bot"


def metrics(chats):
    """Definitions are the same as in docs/discovery.md."""
    rescued = [c for c in chats if c["outcome"] in RESCUED]
    resolved = rescued + [c for c in chats if c["outcome"] == "rto"]
    minutes = [(_time(c["resolved_at"]) - _time(c["created_at"])).total_seconds() / 60 for c in resolved]
    return {
        "contacted": len(chats),
        "resolved": len(resolved),
        "rescued": len(rescued),
        "rescued_percent": round(100 * len(rescued) / len(chats)) if chats else None,
        "minutes_to_resolve": round(median(minutes), 1) if minutes else None,
        "ai_cost_per_rescue": round(sum(c["ai_cost"] for c in chats) / len(rescued), 2) if rescued else None,
    }


@private.get("/chats")
def list_chats(status: Status | None = None, reason: str = "", language: str = "", search: str = "",
               tests: bool = False):
    everything = get_db().chats_with_last_message()
    real = [c for c in everything if not c["is_test"]]
    chats = everything if tests else real
    words = search.lower().split()

    def matches(c):
        text = f"{c['awb']} {c['ndr']['brand']} {c['ndr']['customer']['name']}".lower()
        return ((not reason or c["ndr"]["reason_code"] == reason)
                and (not language or c["language"] == language) and all(word in text for word in words))

    chats = [c | {"status": status_of(c)} for c in chats if matches(c)]
    counts = {name: sum(c["status"] == name for c in chats) for name in Status.__args__}
    shown = [c for c in chats if not status or c["status"] == status]
    return {
        "metrics": metrics(real),  # test chats and filters never change these
        "counts": counts | {"all": len(chats)},
        "matching": len(shown),
        "chats": [{
            "id": c["id"], "awb": c["awb"], "status": c["status"], "is_test": c["is_test"],
            "customer": c["ndr"]["customer"]["name"], "brand": c["ndr"]["brand"],
            "reason": c["ndr"]["reason_code"], "language": c["language"],
            "last_text": c["last_text"][:140], "last_sender": c["last_sender"], "last_at": c["last_at"],
        } for c in shown[:MAX_ROWS]],
    }


@private.get("/insights")
def insights():
    """Everything the Insights page draws. Test chats are left out."""
    chats = [c for c in get_db().chats_with_last_message() if not c["is_test"]]
    replied = get_db().chats_with_a_reply()
    numbers = metrics(chats)

    def rates(key):
        """Rescued out of contacted for each value, the biggest group first."""
        groups = {}
        for c in chats:
            group = groups.setdefault(key(c) or "", {"contacted": 0, "rescued": 0})
            group["contacted"] += 1
            group["rescued"] += c["outcome"] in RESCUED
        return sorted(({"name": name} | g for name, g in groups.items()), key=lambda g: -g["contacted"])

    this_hour = datetime.now(IST).replace(minute=0, second=0, microsecond=0)
    hours = [{"hour": (this_hour - timedelta(hours=n)).isoformat(), "rescued": 0, "returned": 0} for n in range(11, -1, -1)]
    for c in chats:
        if c["outcome"] in RESCUED or c["outcome"] == "rto":
            index = 11 - int((this_hour + timedelta(hours=1) - _time(c["resolved_at"])).total_seconds() // 3600)
            if 0 <= index <= 11:
                hours[index]["rescued" if c["outcome"] in RESCUED else "returned"] += 1
    return {
        "funnel": {"contacted": len(chats), "replied": sum(c["id"] in replied for c in chats),
                   "resolved": numbers["resolved"], "rescued": numbers["rescued"]},
        "reasons": rates(lambda c: c["ndr"]["reason_code"]),
        "languages": rates(lambda c: c["language"]),
        "hours": hours,
        # The brief says each return costs the brand 150 to 200 rupees.
        "freight_avoided": [numbers["rescued"] * 150, numbers["rescued"] * 200],
    }


@private.get("/export.csv")
def export():
    """All real chats for a spreadsheet, without phone numbers or addresses."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["awb", "brand", "reason", "language", "status", "outcome", "started_ist", "resolved_ist", "ai_cost_inr"])
    for c in get_db().chats_with_last_message():
        if not c["is_test"]:
            row = [c["awb"], c["ndr"]["brand"], c["ndr"]["reason_code"], c["language"], status_of(c), c["outcome"],
                   _ist(c["created_at"]), _ist(c["resolved_at"]), round(c["ai_cost"], 3)]
            # A leading = + - @ could run as a formula in a spreadsheet.
            writer.writerow([f"'{v}" if isinstance(v, str) and v[:1] in "=+-@" and v else v for v in row])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=ndr-chats.csv"})


@private.get("/chats/{id}")
def read_chat(id: str):
    chat = _load(id)
    ndr, details, timeline = chat["ndr"], chat["details"], get_db().timeline(chat["awb"])
    new_address = None
    if any(e["type"] == "ADDRESS_UPDATED" for e in timeline) and details.get("line1"):
        parts = (details["line1"], details.get("landmark"), ndr["address"]["city"], details.get("pincode"))
        new_address = ", ".join(part for part in parts if part)
    return {
        "new_address": new_address,
        "open_dates": [] if chat["is_test"] or any(e["type"] == "REATTEMPT_SCHEDULED" for e in timeline)
                      else live_agent().open_dates(),
        "id": id, "awb": chat["awb"], "status": status_of(chat), "owner": chat["owner"],
        "is_test": chat["is_test"], "language": chat["language"], "outcome": chat["outcome"],
        "customer": ndr["customer"]["name"], "phone": ndr["customer"]["phone"], "address": ndr["address"],
        "brand": ndr["brand"], "reason": ndr["reason_code"], "remark": ndr.get("courier_remark", ""),
        "items": [item["name"] for item in ndr["items"]], "amount": ndr["cod_amount"],
        "opted_out": get_db().is_opted_out(chat["customer_key"]),
        "messages": [{"id": m["id"], "sender": m["sender"], "text": m["text"], "at": m["created_at"]}
                     for m in get_db().get_messages(id)],
        "timeline": [{"type": e["type"], "detail": e["detail"], "at": e["created_at"]}
                     for e in timeline],
    }


# ---- acting ----

class TeamMessage(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    confirmed: bool = False  # sent again after the warning about money


@private.post("/chats/{id}/take-over")
def take_over(id: str):
    _load(id)
    live_agent().take_over(id)
    return {"ok": True}


@private.post("/chats/{id}/hand-back")
def hand_back(id: str):
    _need_team(id)
    live_agent().hand_back(id)
    return {"ok": True}


@private.post("/chats/{id}/done")
def mark_done(id: str):
    _need_team(id)
    live_agent().mark_done(id)
    return {"ok": True}


@private.post("/chats/{id}/messages")
def send_message(id: str, body: TeamMessage):
    _need_team(id)
    if mentions_money_offer(body.text) and not body.confirmed:
        raise HTTPException(422, "money")
    try:
        get_db().add_message(id, "human", body.text)
    except OptedOut:
        raise HTTPException(409, "This customer said STOP, so no message can be sent.")
    return {"ok": True}


class Booking(BaseModel):
    date: str = Field(max_length=10)
    slot: Literal["morning", "afternoon", "evening"]


@private.post("/chats/{id}/book")
def book(id: str, body: Booking):
    _need_team(id)
    chat = _load(id)
    if chat["is_test"] or get_db().is_opted_out(chat["customer_key"]):
        raise HTTPException(409, "A delivery can't be booked from this chat.")
    try:
        return {"result": live_agent().book(id, body.date, body.slot)}
    except ValueError as error:
        raise HTTPException(409, str(error))
    except WriteInProgress:
        raise HTTPException(409, "Another change for this shipment is still being saved.")


def _load(id):
    chat = get_db().get_conversation(id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    return chat


def _need_team(id):
    if _load(id)["owner"] != "human":
        raise HTTPException(409, "Take over the chat first.")


def _time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _ist(text):
    return f"{_time(text).astimezone(IST):%Y-%m-%d %H:%M}" if text else ""


router.include_router(private)
