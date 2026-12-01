"""What links a message to an earlier one: the same thing asked again (SPEC section 7), and a message that
points back to the sender's own last booking [design 1 Dec, part 2].

Only reading happens here. What a repeat leads to is decided in agent/gate.py, under agent/policy.py.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from agent import memory, policy


@dataclass(frozen=True)
class Earlier:
    """An earlier request for the same thing that is still being handled, or was just done."""

    request_id: int
    state: str  # "open": a card is waiting for a person; "done": a change was made minutes ago
    priority: str | None = None
    action: SimpleNamespace | None = None  # the change: `.tool` and `.result`


@dataclass(frozen=True)
class Source:
    """The earlier request a message points back to."""

    request_id: int
    intent: str
    entities: dict
    booking_id: str


def _minutes(moment: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(moment)).total_seconds() / 60


@dataclass(frozen=True)
class Edit:
    """An edited message that changes the amount of the one charge the message made."""

    booking_id: str
    reason: str
    made: int  # what was charged
    total: int  # what the edit now says
    auto: bool
    made_at: str


# The message's own requests, and whatever answered their questions, however many steps on.
_MESSAGE = (
    "WITH RECURSIVE mine(id) AS (SELECT id FROM requests WHERE message_id = ? AND hostel_id IS ? "
    "AND chat_id IS ? UNION SELECT c.id FROM requests c JOIN mine ON c.parent_id = mine.id) "
)
_CHANGES = (
    "SELECT DISTINCT a.* FROM tool_calls t JOIN actions a ON a.id = json_extract(t.result, '$.id') "
    "AND a.tool = t.name WHERE t.request_id IN mine AND t.error IS NULL"
)
_FIRST_READING = (
    "SELECT entities FROM requests WHERE id IN mine AND intent = 'add_charge' ORDER BY id LIMIT 1"
)


def edited_charge(conn, event, wanted: list) -> Edit | None:
    """None unless the message made exactly one change, a charge still on the bill, and the edit is that
    charge with the same booking and reason."""
    if len(wanted) != 1 or wanted[0]["intent"] != "add_charge":
        return None
    entities = wanted[0]["entities"]
    total = entities.get("amount")
    if type(total) is not int:
        return None
    here = (event.message_id, event.group_hostel, event.chat_id)
    made = conn.execute(_MESSAGE + _CHANGES, here).fetchall()
    if len(made) != 1 or made[0]["tool"] != "add_charge" or made[0]["undone_at"] is not None:
        return None
    charged = json.loads(made[0]["result"])
    first = conn.execute(_MESSAGE + _FIRST_READING, here).fetchone()
    before = json.loads(first["entities"] or "{}") if first else {}
    if entities.get("booking_id"):
        same_booking = str(entities["booking_id"]).upper() == made[0]["booking_id"]
    else:
        same_booking = entities.get("room") is not None and entities.get("room") == before.get("room")
    same_reason = policy.reason_words(entities.get("reason")) == policy.reason_words(charged["reason"])
    if not (same_booking and same_reason):
        return None
    return Edit(made[0]["booking_id"], charged["reason"], charged["amount"], total, bool(made[0]["auto"]),
                made[0]["created_at"])  # fmt: skip


def billed(charges, reason: str) -> list:
    """The booking's charges for this reason, as [charge ID, amount]."""
    wanted = policy.reason_words(reason)
    return sorted([c.id, c.amount] for c in charges if policy.reason_words(c.reason) == wanted)


def names_a_guest(conn, hostel: str, text: str) -> bool:
    """Whether any word is the first name of one of this hostel's guests, however short."""
    rows = conn.execute("SELECT g.name FROM guests g JOIN bookings b ON b.guest_id = g.id "
                        "WHERE b.hostel_id = ?", (hostel,))  # fmt: skip
    first = {words[0] for row in rows if (words := memory.words_of(row["name"]))}
    return bool(first & set(memory.words_of(text)))


def source(conn, hostel: str, chat_id, sender, update_id, message_id, now: datetime) -> Source | None:
    """The sender's latest earlier message in this chat, if it was recent and about exactly one booking. Code
    never looks further back than that one message. "Earlier" means sent before this one: not this message's
    own earlier version, and not one saved after it that is still waiting. Where a message saved in an outage
    has been run, its saved row stands for nothing: the run's rows do."""
    if sender is None:
        return None
    mine = ("FROM requests WHERE hostel_id = ? AND chat_id IS ? AND staff_id = ? "
            "AND decision IS NOT 'ignore' AND json_extract(pending, '$.state') IS NOT 'replayed' "
            "AND message_id < ? ")  # fmt: skip
    here = (hostel, chat_id, sender, message_id)
    latest = conn.execute(f"SELECT update_id {mine} AND update_id IS NOT ? ORDER BY id DESC LIMIT 1",
                          (*here, update_id)).fetchone()  # fmt: skip
    if latest is None:
        return None
    rows = conn.execute(f"SELECT id, ts, intent, entities, booking_id {mine} AND update_id IS ? ORDER BY id",
                        (*here, latest["update_id"])).fetchall()  # fmt: skip
    last = rows[-1]
    if len({row["booking_id"] for row in rows}) != 1 or last["booking_id"] is None:
        return None
    if not 0 <= _minutes(last["ts"], now) <= policy.QUESTION_MINUTES:
        return None
    return Source(last["id"], last["intent"], json.loads(last["entities"] or "{}"), last["booking_id"])


def fix_tried(conn, hostel: str, intent: str, booking_id: str, request_id: int,
              now: datetime) -> Earlier | None:  # fmt: skip
    """What was already done about this problem on this booking in the last 30 minutes: "open", a person has
    it; "done", the agent made a change."""
    rows = conn.execute(
        "SELECT id, ts FROM requests WHERE hostel_id = ? AND intent = ? AND booking_id = ? AND id < ? "
        "ORDER BY id DESC", (hostel, intent, booking_id, request_id)).fetchall()  # fmt: skip
    for row in rows:
        card = conn.execute("SELECT priority FROM approvals WHERE request_id = ? AND state = 'pending' "
                            "ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()  # fmt: skip
        if card and 0 <= _minutes(row["ts"], now) <= policy.QUESTION_MINUTES:
            return Earlier(row["id"], "open", priority=card["priority"])
    for row in rows:
        if change := _recent_change(conn, row["id"], now, policy.QUESTION_MINUTES):
            return Earlier(row["id"], "done", action=change)
    return None


def same_ask(intent: str, entities: dict, booking_id: str | None) -> tuple | None:
    """What two requests must share to count as one. None whenever that cannot be told for certain: a second
    card costs less than a request that is lost [design, part 3]."""
    room = entities.get("room")
    where = booking_id or (("room", str(room)) if room is not None else None)
    if where is None:
        return None
    words = frozenset(policy.reason_words(entities.get("reason")))
    if intent == "add_charge":
        amount = entities.get("amount")
        return (intent, where, amount, words) if amount is not None and words else None
    if intent == "bed_move":
        bed = entities.get("to_bed")
        return None if bed is None else (intent, where, str(bed), str(entities.get("to_room") or ""))
    if intent == "locker_reset":
        return intent, where, str(entities.get("locker") or "")
    if intent in policy.ONE_PER_BOOKING:
        return (intent, where) if booking_id else None
    if intent in policy.CARD_ONLY:
        return (intent, where, words) if words else None
    return None


def _recent_change(conn, request_id: int, now: datetime,
                   within: int = policy.REPEAT_MINUTES) -> SimpleNamespace | None:  # fmt: skip
    """The latest change this request made, if it is inside the window and still in effect."""
    rows = conn.execute(
        "SELECT a.tool, a.result, a.created_at FROM tool_calls t JOIN actions a "
        "ON a.id = json_extract(t.result, '$.id') AND a.tool = t.name "
        "WHERE t.request_id = ? AND t.error IS NULL AND a.undone_at IS NULL "
        "AND a.tool != 'undo_last_action' ORDER BY a.id DESC", (request_id,))  # fmt: skip
    for row in rows:
        if 0 <= _minutes(row["created_at"], now) <= within:
            return SimpleNamespace(tool=row["tool"], result=json.loads(row["result"]))
    return None


def find_repeat(conn, hostel: str, request_id: int, key: tuple, now: datetime) -> Earlier | None:
    """The newest earlier request for the same thing that is open or just done. Another part of the same
    message is not an earlier request."""
    rows = conn.execute(
        "SELECT id, intent, entities, booking_id FROM requests WHERE hostel_id = ? AND intent = ? AND id < ? "
        "AND update_id IS NOT (SELECT update_id FROM requests WHERE id = ?) ORDER BY id DESC",
        (hostel, key[0], request_id, request_id)).fetchall()  # fmt: skip
    for row in rows:
        if same_ask(row["intent"], json.loads(row["entities"] or "{}"), row["booking_id"]) != key:
            continue
        card = conn.execute("SELECT priority FROM approvals WHERE request_id = ? AND state = 'pending' "
                            "ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()  # fmt: skip
        if card:
            return Earlier(row["id"], "open", priority=card["priority"])
        if change := _recent_change(conn, row["id"], now):
            return Earlier(row["id"], "done", action=change)
    return None
