"""The two endpoints AccioJob's automated tests call. Plan step 7.

They use the same agent as real chats. Only the TMS key differs: each test
sends its own, and it is kept in memory only, never in the database.
"""
import os
import uuid
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.agent import Agent
from app.db import Database
from app.tms import TMSClient, TMSRejected, TMSUnavailable


def require_eval_enabled():
    if os.getenv("EVAL_ENABLED", "false").lower() != "true":
        raise HTTPException(404)


router = APIRouter(prefix="/api/eval", dependencies=[Depends(require_eval_enabled)])
_agents = {}  # conversation id -> the agent holding that test's TMS key


class StartConversation(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class CustomerMessage(BaseModel):
    text: str = Field(max_length=4000)


@lru_cache
def get_db():
    return Database()


@lru_cache(maxsize=100)
def get_tms(api_key):
    return TMSClient(api_key)


@router.post("/conversations")
def start_conversation(body: StartConversation):
    tms = get_tms(body.tms_api_key)
    try:
        ndrs = tms.get_ndrs_for_awb(body.awb)
    except TMSRejected as error:
        raise HTTPException(401 if error.status_code in (401, 403) else 404, "TMS refused the request")
    except TMSUnavailable:
        raise HTTPException(503, "TMS is not answering, please try again")
    if not ndrs:
        raise HTTPException(404, "No NDR for this AWB")
    ndr = max(ndrs, key=lambda n: n["attempted_at"])

    agent = Agent(get_db(), tms, is_test=True)
    # Test shipments share phone numbers, so STOP is tied to the AWB here.
    customer = f"test:{body.awb}"
    id, messages = agent.start(ndr, customer)
    if any(m["sender"] == "customer" for m in get_db().get_messages(id)):
        # This NDR was already used in a test, so begin a new chat.
        id, messages = agent.start(ndr | {"ndr_id": f"{ndr['ndr_id']}#{uuid.uuid4().hex[:8]}"}, customer)
    _agents[id] = agent
    return {"conversation_id": id, "messages": _as_json(messages)}


@router.post("/conversations/{conversation_id}/messages")
def send_message(conversation_id: str, body: CustomerMessage):
    agent = _agents.get(conversation_id)
    if not agent:
        raise HTTPException(404, "Unknown conversation, please start it again")
    # handle() returns only after the TMS write has finished.
    return {"messages": _as_json(agent.handle(conversation_id, body.text))}


def _as_json(messages):
    return [{"text": text} for text in messages]
