"""What links a message to an earlier one: so far, the same thing asked again (SPEC section 7).

Only reading happens here. What a repeat leads to is decided in agent/gate.py, under agent/policy.py.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from agent import policy


@dataclass(frozen=True)
class Earlier:
    """An earlier request for the same thing that is still being handled, or was just done."""

    request_id: int
    state: str  # "open": a card is waiting for a person; "done": a change was made minutes ago
    priority: str | None = None
    action: SimpleNamespace | None = None  # the change: `.tool` and `.result`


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


def _recent_change(conn, request_id: int, now: datetime) -> SimpleNamespace | None:
    """The latest change this request made, if it is inside the window and still in effect."""
    rows = conn.execute(
        "SELECT a.tool, a.result, a.created_at FROM tool_calls t JOIN actions a "
        "ON a.id = json_extract(t.result, '$.id') AND a.tool = t.name "
        "WHERE t.request_id = ? AND t.error IS NULL AND a.undone_at IS NULL "
        "AND a.tool != 'undo_last_action' ORDER BY a.id DESC", (request_id,))  # fmt: skip
    for row in rows:
        age = (now - datetime.fromisoformat(row["created_at"])).total_seconds() / 60
        if 0 <= age <= policy.REPEAT_MINUTES:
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
