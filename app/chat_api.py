"""The customer's chat page and its API. Plan step 8.

A chat link holds a random id that can't be guessed, so it works like a
password for that one conversation."""
import os
import random
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.agent import Agent
from app.db import get_db
from app.tms import TMSClient, TMSError

STATIC = Path(__file__).parent / "static"
router = APIRouter()


@lru_cache
def get_agent():
    """The agent for real chats, or None if no TMS key is set."""
    key = os.getenv("TMS_API_KEY")
    return Agent(get_db(), TMSClient(key)) if key else None


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class Demo(BaseModel):
    reason: Literal["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED",
                    "CUSTOMER_REFUSED", "COD_NOT_READY"]
    language: Literal["en", "hinglish", "hi", "ta"]


@router.get("/")
def home_page():
    return FileResponse(STATIC / "index.html")


@router.get("/chat/{conversation_id}")
def chat_page(conversation_id: str):
    _load(conversation_id)
    return FileResponse(STATIC / "chat.html")


@router.get("/api/chats/{conversation_id}")
def read_chat(conversation_id: str, after: int = 0):
    """Messages newer than `after`. The page asks every two seconds."""
    chat = _load(conversation_id)
    return {
        "brand": chat["ndr"]["brand"],
        "with_team": chat["owner"] == "human",
        "quick_replies": _agent().quick_replies(conversation_id),
        "messages": [{"id": m["id"], "sender": m["sender"], "text": m["text"], "at": m["created_at"]}
                     for m in get_db().get_messages(conversation_id) if m["id"] > after],
    }


@router.post("/api/chats/{conversation_id}/messages")
def send_message(conversation_id: str, body: Message):
    _load(conversation_id)
    _agent().handle(conversation_id, body.text)
    return {"ok": True}  # the page reads the replies from read_chat


@router.post("/api/demo")
def start_demo(body: Demo):
    """Open a chat for a sandbox shipment with this problem, so anyone can try
    the bot without waiting for a real failed delivery."""
    agent = _agent()
    known = agent.db.known_ndr_ids()
    try:
        # Start on a random page, so demos don't all fight over the same rows.
        for first_page in (random.randint(1, 30), 1):
            for ndr in agent.tms.iter_ndrs(first_page=first_page, reserve=0):
                if ndr["reason_code"] == body.reason and ndr["ndr_id"] not in known:
                    ndr["customer"]["preferred_language"] = body.language
                    id, _ = agent.start(ndr)
                    return {"url": f"/chat/{id}"}
    except TMSError:
        raise HTTPException(503, "The TMS sandbox is not answering. Please try again.")
    raise HTTPException(404, "No unused sandbox shipment with this problem is left.")


def _agent():
    agent = get_agent()
    if not agent:
        raise HTTPException(503, "TMS_API_KEY is not set on the server")
    return agent


def _load(conversation_id):
    chat = get_db().get_conversation(conversation_id)
    if not chat or chat["is_test"]:  # eval chats use another TMS key
        raise HTTPException(404, "Chat not found")
    return chat
