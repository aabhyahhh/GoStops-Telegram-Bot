"""The request log as the feedback loop reads it, and the signals that a request may have gone wrong
[design: feedback loop, parts 1 and 2].

Nothing here changes a booking. `reconcile` compares what the agent changed with the bookings as they are now.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from agent import db, tools


@dataclass(frozen=True)
class Request:
    """One request, however many rows it took."""

    log: str  # the file it came from, by name
    id: int  # its first row
    ts: datetime  # when the message was sent
    hostel: str | None
    intent: str | None
    outcome: str | None
    entities: dict
    booking_id: str | None
    tool: str | None  # the last change it made
    flags: set
    feedback: str | None
    override: str | None
    label: str | None
    resolved_at: datetime | None
    lesson_ids: list
    rows: tuple  # the IDs of its rows in the log
    source: str  # the log's own mark, which a rename does not change; its file name if it has none


# --- reconciliation ----------------------------------------------------------------------------------------


_MADE_BY = (
    "SELECT request_id FROM tool_calls WHERE name = ? AND error IS NULL "
    "AND json_extract(result, '$.id') = ? ORDER BY id LIMIT 1"
)


def _made_by(conn, action) -> int | None:
    row = conn.execute(_MADE_BY, (action["tool"], action["id"])).fetchone()
    return row["request_id"] if row else None


def _reversed_elsewhere(conn, action) -> bool:
    """Whether a charge or a move is no longer in effect, and the agent itself did not change that."""
    made = json.loads(action["result"])
    if action["tool"] == "add_charge":
        charge = conn.execute("SELECT removed_at FROM charges WHERE id = ?", (made["charge_id"],)).fetchone()
        return charge is None or charge["removed_at"] is not None
    booking = conn.execute("SELECT status FROM bookings WHERE id = ?", (action["booking_id"],)).fetchone()
    if booking is None or booking["status"] in db.CLOSED_STATUSES:
        return False  # leaving gives the bed up: nobody reversed anything
    held = conn.execute("SELECT 1 FROM booking_beds WHERE booking_id = ? AND bed_id = ?",
                        (action["booking_id"], made["to_bed"])).fetchone()  # fmt: skip
    changed_since = conn.execute(
        "SELECT 1 FROM actions WHERE booking_id = ? AND id > ? AND tool IN ('move_bed', 'undo_last_action')",
        (action["booking_id"], action["id"])).fetchone()  # fmt: skip
    return held is None and changed_since is None


def reconcile(conn) -> dict:
    """Mark the requests whose change was undone through the agent, or reversed by someone else. Returns how
    many were marked now; running it again marks nothing twice."""
    marked = {"undone": 0, "reversed": 0}
    rows = conn.execute(
        "SELECT * FROM actions WHERE tool IN ('add_charge', 'move_bed') ORDER BY id"
    ).fetchall()
    for action in rows:
        request_id = _made_by(conn, action)
        if request_id is None:
            continue
        request = db.get_request(conn, request_id)
        if action["undone_at"] is not None:
            if "undone" not in (request["flags"] or []):
                db.update(conn, "requests", request_id, flags=[*(request["flags"] or []), "undone"])
                marked["undone"] += 1
        elif request["human_override"] is None and _reversed_elsewhere(conn, action):
            db.update(conn, "requests", request_id, human_override="reversed")
            marked["reversed"] += 1
    return marked


# --- one request -------------------------------------------------------------------------------------------


def _replayed(row) -> bool:
    return bool(row["pending"]) and row["pending"].get("state") == "replayed"


def _chains(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """(when it began, its rows) for each request. A question's answer joins the question. A message that was
    saved during an outage and then run begins when it was sent; its saved row stands for nothing else, and
    each request run from it is one of its own."""
    by_id = {row["id"]: row for row in rows}
    chains, began = {}, {}
    for row in rows:
        if _replayed(row):
            continue
        root = row
        while (parent := by_id.get(root["parent_id"])) and not _replayed(parent):
            root = parent
        chains.setdefault(root["id"], []).append(row)
        saved = by_id.get(root["parent_id"])
        began[root["id"]] = saved["ts"] if saved else root["ts"]
    return [(began[key], chains[key]) for key in sorted(chains)]


def _last(rows, key):
    return next((row[key] for row in reversed(rows) if row[key]), None)


# Columns added after v0 and v1. A log kept from then is read as one where they were never filled.
ADDED_LATER = dict.fromkeys(("pending", "booking_id", "lessons"))


def requests(conn, log: str) -> list[Request]:
    """Every request in the log, oldest first."""
    rows = [ADDED_LATER | db.decode(row) for row in conn.execute("SELECT * FROM requests ORDER BY id")]
    writes = {}
    marks = ",".join("?" * len(tools.WRITES))
    changes = f"SELECT request_id, name FROM tool_calls WHERE error IS NULL AND name IN ({marks}) ORDER BY id"
    for call in conn.execute(changes, tuple(tools.WRITES)):
        # An Undo button is logged under the request it takes back: that request still did what it did.
        if call["name"] != "undo_last_action" or call["request_id"] not in writes:
            writes[call["request_id"]] = call["name"]
    found, source = [], db.run_of(conn) or log
    for began, chain in _chains(rows):
        said = {row["feedback"] for row in chain}
        finished = chain[-1]["resolved_at"]
        found.append(Request(
            log=log, id=chain[0]["id"], ts=datetime.fromisoformat(began), hostel=chain[0]["hostel_id"],
            intent=_last(chain, "intent"), outcome=chain[-1]["outcome"],
            entities=_last(chain, "entities") or {},
            booking_id=_last(chain, "booking_id"),
            tool=next((writes[row["id"]] for row in reversed(chain) if row["id"] in writes), None),
            flags={flag for row in chain for flag in row["flags"] or []},
            feedback="down" if "down" in said else "up" if "up" in said else None,
            override=_last(chain, "human_override"), label=_last(chain, "error_label"),
            resolved_at=datetime.fromisoformat(finished) if finished else None,
            lesson_ids=sorted({i for row in chain for i in row["lessons"] or []}),
            rows=tuple(row["id"] for row in chain), source=source))  # fmt: skip
    return found
