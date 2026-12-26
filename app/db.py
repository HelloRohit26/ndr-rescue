"""Database: conversations, messages, timeline events, TMS writes, opt-outs. Plan step 4.

Locally this is a SQLite file. On the server, set DATABASE_URL to Postgres so
the data survives restarts and deploys.
"""
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

metadata = sa.MetaData()

conversations = sa.Table(
    "conversations", metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("ndr_id", sa.String, nullable=False, unique=True),  # one chat per NDR
    sa.Column("awb", sa.String, nullable=False, index=True),
    sa.Column("customer_key", sa.String, nullable=False),  # who an opt-out applies to
    sa.Column("is_test", sa.Boolean, nullable=False),  # started by the eval endpoints
    sa.Column("ndr", sa.JSON, nullable=False),  # the NDR as the TMS sent it
    sa.Column("language", sa.String),  # empty until we know it
    sa.Column("state", sa.String, nullable=False),
    sa.Column("details", sa.JSON, nullable=False),  # what the agent has collected so far
    sa.Column("owner", sa.String, nullable=False),  # bot or human
    sa.Column("outcome", sa.String),
    sa.Column("reminded_at", sa.String),
    sa.Column("ai_cost", sa.Float, nullable=False),  # in rupees
    sa.Column("created_at", sa.String, nullable=False),
    sa.Column("resolved_at", sa.String),
)

messages = sa.Table(
    "messages", metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("conversation_id", sa.ForeignKey("conversations.id"), nullable=False, index=True),
    sa.Column("sender", sa.String, nullable=False),  # customer, bot or human
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("created_at", sa.String, nullable=False),
)

# The timeline. Rows are only ever added, never changed.
events = sa.Table(
    "events", metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("awb", sa.String, nullable=False, index=True),
    sa.Column("type", sa.String, nullable=False),
    sa.Column("detail", sa.String, nullable=False),
    sa.Column("created_at", sa.String, nullable=False),
)

# Every change we ask the TMS to make, saved BEFORE the TMS is called.
writes = sa.Table(
    "writes", metadata,
    sa.Column("key", sa.String, primary_key=True),  # the idempotency key
    sa.Column("conversation_id", sa.ForeignKey("conversations.id"), nullable=False),
    sa.Column("awb", sa.String, nullable=False),
    sa.Column("action", sa.String, nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("status", sa.String, nullable=False),  # pending, done or rejected
    sa.Column("created_at", sa.String, nullable=False),
)
# The database itself allows only one unfinished write per conversation. Opt-outs
# are not counted, because STOP must work even while a booking is unfinished.
_unfinished = sa.and_(writes.c.status == "pending", writes.c.action != "opt-out")
sa.Index("one_pending_write", writes.c.conversation_id, unique=True,
         sqlite_where=_unfinished, postgresql_where=_unfinished)

opt_outs = sa.Table(
    "opt_outs", metadata,
    sa.Column("customer_key", sa.String, primary_key=True),
    sa.Column("created_at", sa.String, nullable=False),
)


class OptedOut(Exception):
    """The customer said STOP, so nothing may be sent to them."""


class WriteInProgress(Exception):
    """A different change for this conversation has not finished yet."""


def now(minus=timedelta()):
    """UTC time as text, in the same format as the TMS. It sorts correctly."""
    return (datetime.now(timezone.utc) - minus).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@lru_cache
def get_db():
    """The one database the server uses."""
    return Database()


class Database:
    def __init__(self, url=None):
        url = url or os.getenv("DATABASE_URL") or "sqlite:///ndr.db"
        # Hosts give postgres:// or postgresql://; SQLAlchemy needs the driver name.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                url = "postgresql+psycopg://" + url[len(prefix):]
        self.engine = sa.create_engine(url, pool_pre_ping=True, hide_parameters=True)
        if self.engine.dialect.name == "sqlite":
            sa.event.listen(self.engine, "connect",
                            lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        metadata.create_all(self.engine)
        # When something was last saved. The background jobs rest when nothing
        # happens, so that a free database can sleep and stay within its limits.
        self.last_saved = time.monotonic()
        sa.event.listen(self.engine, "commit", self._note_save)

    def _note_save(self, connection):
        self.last_saved = time.monotonic()

    def close(self):
        self.engine.dispose()

    def _rows(self, query):
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    # ---- conversations ----

    def start_conversation(self, ndr, customer_key=None, is_test=False):
        """Returns (conversation, created). Polling sees the same NDR many
        times, so an existing conversation is returned instead of a second one.

        customer_key defaults to the phone number, so STOP covers all brands."""
        row = {
            "id": str(uuid.uuid4()),
            "ndr_id": ndr["ndr_id"],
            "awb": ndr["awb"],
            "customer_key": customer_key or ndr["customer"]["phone"],
            "is_test": is_test,
            "ndr": ndr,
            "language": ndr["customer"].get("preferred_language"),
            "state": "open",
            "details": {},
            "owner": "bot",
            "ai_cost": 0.0,
            "created_at": now(),
        }
        try:
            with self.engine.begin() as conn:
                conn.execute(conversations.insert().values(row))
                _add_event(conn, ndr["awb"], "DELIVERY_FAILED", ndr["reason_code"],
                           at=ndr["attempted_at"])
                _add_event(conn, ndr["awb"], "CONVERSATION_STARTED")
            return self.get_conversation(row["id"]), True
        except IntegrityError:
            found = self._rows(conversations.select().where(
                conversations.c.ndr_id == ndr["ndr_id"]))
            if not found:
                raise
            return found[0], False

    def get_conversation(self, conversation_id):
        """Returns None if there is no such conversation."""
        rows = self._rows(conversations.select().where(conversations.c.id == conversation_id))
        return rows[0] if rows else None

    def update_conversation(self, conversation_id, event=None, detail="", **changes):
        """Change columns and, if given, add a timeline event in the same step."""
        with self.engine.begin() as conn:
            conversation = _load(conn, conversation_id)
            if changes:
                conn.execute(conversations.update()
                             .where(conversations.c.id == conversation_id).values(changes))
            if event:
                _add_event(conn, conversation["awb"], event, detail)

    def known_ndr_ids(self):
        with self.engine.connect() as conn:
            return set(conn.execute(sa.select(conversations.c.ndr_id)
                                    .where(~conversations.c.is_test)).scalars())

    def silent_since(self, time):
        """Real chats where the bot asked something before `time` and the
        customer has not answered."""
        last = sa.select(sa.func.max(messages.c.id)).group_by(messages.c.conversation_id)
        return self._rows(sa.select(conversations).join(messages).where(
            messages.c.id.in_(last),
            ~conversations.c.is_test, conversations.c.owner == "bot",
            conversations.c.state.not_in(["resolved", "closed", "saving", "opted_out"]),
            messages.c.sender == "bot", messages.c.created_at <= time))

    def add_ai_cost(self, conversation_id, rupees):
        with self.engine.begin() as conn:
            conn.execute(conversations.update().where(conversations.c.id == conversation_id)
                         .values(ai_cost=conversations.c.ai_cost + rupees))

    def chats_with_last_message(self):
        """Every chat for the ops console, the most recently active first."""
        last = sa.select(sa.func.max(messages.c.id)).group_by(messages.c.conversation_id)
        return self._rows(sa.select(
            conversations, messages.c.text.label("last_text"), messages.c.sender.label("last_sender"),
            messages.c.created_at.label("last_at"),
        ).join(messages).where(messages.c.id.in_(last)).order_by(messages.c.id.desc()))

    def chats_with_a_reply(self):
        """Ids of the chats in which the customer wrote something."""
        with self.engine.connect() as conn:
            return set(conn.execute(sa.select(messages.c.conversation_id).distinct()
                                    .where(messages.c.sender == "customer")).scalars())

    # ---- messages ----

    def add_message(self, conversation_id, sender, text):
        """Save a message. Call this before sending: it raises OptedOut if the
        customer must not be messaged."""
        with self.engine.begin() as conn:
            conversation = _load(conn, conversation_id)
            if sender != "customer" and _is_opted_out(conn, conversation["customer_key"]):
                raise OptedOut()
            _add_message(conn, conversation, sender, text)

    def get_messages(self, conversation_id):
        return self._rows(messages.select()
                          .where(messages.c.conversation_id == conversation_id)
                          .order_by(messages.c.id))

    # ---- timeline ----

    def timeline(self, awb):
        return self._rows(events.select().where(events.c.awb == awb)
                          .order_by(events.c.created_at, events.c.id))

    # ---- opt-outs ----

    def opt_out(self, conversation_id, confirmation):
        """Block the customer and save the one confirmation we may send.
        Returns False, and saves nothing, if they had already opted out."""
        try:
            with self.engine.begin() as conn:
                conversation = _load(conn, conversation_id)
                conn.execute(opt_outs.insert().values(
                    customer_key=conversation["customer_key"], created_at=now()))
                _add_event(conn, conversation["awb"], "OPTED_OUT")
                conn.execute(conversations.update()
                             .where(conversations.c.id == conversation_id).values(state="opted_out"))
                _add_message(conn, conversation, "bot", confirmation)
            return True
        except IntegrityError:
            return False

    def is_opted_out(self, customer_key):
        with self.engine.connect() as conn:
            return _is_opted_out(conn, customer_key)

    # ---- TMS writes ----

    def begin_write(self, conversation_id, action, payload):
        """Save a change and its idempotency key before calling the TMS.
        Asking again for the same unfinished change returns the same key."""
        try:
            with self.engine.begin() as conn:
                conversation = _load(conn, conversation_id)
                row = {
                    "key": str(uuid.uuid4()),
                    "conversation_id": conversation_id,
                    "awb": conversation["awb"],
                    "action": action,
                    "payload": payload,
                    "status": "pending",
                    "created_at": now(),
                }
                conn.execute(writes.insert().values(row))
            return row
        except IntegrityError:
            for row in self._rows(writes.select().where(
                    writes.c.conversation_id == conversation_id,
                    writes.c.status == "pending")):
                if row["action"] == action and row["payload"] == payload:
                    return row
            raise WriteInProgress() from None

    def finish_write(self, key, event, detail="", outcome=None, rejected=False):
        """Record the TMS answer. With an outcome, the conversation is resolved.
        Returns False if this write was already finished."""
        with self.engine.begin() as conn:
            changed = conn.execute(
                writes.update().where(writes.c.key == key, writes.c.status == "pending")
                .values(status="rejected" if rejected else "done")).rowcount
            if not changed:
                return False
            row = conn.execute(writes.select().where(writes.c.key == key)).mappings().one()
            _add_event(conn, row["awb"], event, detail)
            if outcome:
                conn.execute(conversations.update()
                             .where(conversations.c.id == row["conversation_id"])
                             .values(state="resolved", outcome=outcome, resolved_at=now()))
            return True

    def pending_writes(self, is_test=False):
        """Writes with no known answer, for example after a crash. Send them
        again with the same key. Test chats use another TMS key, so they are
        kept apart."""
        return self._rows(sa.select(writes).join(conversations)
                          .where(writes.c.status == "pending", conversations.c.is_test == is_test)
                          .order_by(writes.c.created_at))


# ---- helpers that run inside an open transaction ----

def _load(conn, conversation_id):
    row = conn.execute(conversations.select().where(
        conversations.c.id == conversation_id)).mappings().first()
    if row is None:
        raise KeyError("No such conversation")
    return row


def _add_event(conn, awb, type, detail="", at=None):
    # The timeline is shown and logged, so keep addresses and phones out of detail.
    conn.execute(events.insert().values(awb=awb, type=type, detail=detail, created_at=at or now()))


def _add_message(conn, conversation, sender, text):
    conn.execute(messages.insert().values(
        conversation_id=conversation["id"], sender=sender, text=text, created_at=now()))
    _add_event(conn, conversation["awb"], f"MESSAGE_FROM_{sender.upper()}")


def _is_opted_out(conn, customer_key):
    return conn.execute(opt_outs.select().where(
        opt_outs.c.customer_key == customer_key)).first() is not None
