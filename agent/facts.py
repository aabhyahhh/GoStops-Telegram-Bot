"""What the permission rules need to know about one request, read from the tools and the database.

Nothing is decided here. Lookups go through `read`, so each one is logged and can fail; a failed read is
raised to the caller, which must not guess.
"""

from dataclasses import asdict
from datetime import datetime

from agent import db, policy, tools


def _bookings(read, hostel, intent, entities) -> tuple[tuple, bool]:
    """(the bookings this request could mean, whether the named one belongs to another hostel)."""
    booking_id = entities.get("booking_id")
    if booking_id:
        try:
            return (read("get_booking", hostel, str(booking_id).upper()),), False
        except tools.WrongHostel:
            return (), True
        except tools.NotFound:
            return (), False
    if intent not in policy.BOOKING_INTENTS | {"service_request", "undo"}:
        return (), False
    clues = {"room": entities.get("room"), "name": entities.get("guest_name"),
             "locker": entities.get("locker")}  # fmt: skip
    clues = {k: v for k, v in clues.items() if v is not None}
    return (tuple(read("find_booking", hostel, **clues)) if clues else ()), False


def source_bed(booking, entities):
    """The bed being moved: the one staff named if the booking holds it, otherwise its first."""
    named = entities.get("from_bed")
    return next((b for b in booking.beds if b.number == named), booking.beds[0] if booking.beds else None)


def _destination(booking, entities) -> tuple[str, bool]:
    """(the room to move into, whether that is an assumption). A booking named by its ID needs no room to be
    found, so a different room given alongside it may well be the destination (G6). It is judged as one, and
    never moved into on that guess."""
    if entities.get("to_room"):
        return entities["to_room"], False
    room = str(entities.get("room") or "")
    if room and entities.get("booking_id") and room not in {bed.room for bed in booking.beds}:
        return room, True
    source = source_bed(booking, entities)
    return (source.room if source else ""), False


def _target_bed(conn, hostel, booking, entities) -> policy.TargetBed | None:
    if entities.get("to_bed") is None:
        return None
    room, assumed = _destination(booking, entities)
    bed_id = f"{hostel}-{room}-{entities['to_bed']}"
    row = conn.execute(
        "SELECT d.is_lower, r.gender, r.bed_class FROM beds d JOIN rooms r ON r.id = d.room_id "
        "WHERE d.id = ? AND r.hostel_id = ?", (bed_id, hostel)).fetchone()  # fmt: skip
    if row is None:
        return policy.TargetBed(bed_id, False, False, False, "", "", assumed)
    marks = ", ".join("?" * len(db.CLOSED_STATUSES))
    holder = conn.execute(
        "SELECT 1 FROM booking_beds bb JOIN bookings b ON b.id = bb.booking_id "
        f"WHERE bb.bed_id = ? AND b.status NOT IN ({marks})", (bed_id, *db.CLOSED_STATUSES)
    ).fetchone()  # fmt: skip
    return policy.TargetBed(bed_id, True, holder is None, bool(row["is_lower"]), row["gender"],
                            row["bed_class"], assumed)  # fmt: skip


def _today(moment: str, now: datetime) -> bool:
    return policy.hostel_day(datetime.fromisoformat(moment)) == policy.hostel_day(now)


def _recent_changes(conn, column: str, value, now: datetime) -> list[str]:
    """When changes were made for a booking or by a person. `column` comes from code. Undo does not count."""
    rows = conn.execute(
        f"SELECT created_at FROM actions WHERE {column} = ? AND tool != 'undo_last_action'", (value,)
    )
    return [r["created_at"] for r in rows if datetime.fromisoformat(r["created_at"]) <= now]


def _age(moment: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(moment)).total_seconds() / 60


def _undo_target(conn, hostel, staff_id, booking_id, now, action_id=None) -> policy.UndoTarget | None:
    found = tools.find_undo_target(conn, hostel, staff_id, booking_id=booking_id, action_id=action_id)
    if found is None:
        return None
    row = conn.execute("SELECT * FROM actions WHERE id = ?", (found.id,)).fetchone()
    return policy.UndoTarget(row["tool"], bool(row["auto"]), _age(row["created_at"], now), row["staff_id"],
                             row["undo"] is not None, row["id"])  # fmt: skip


def _undo_options(conn, hostel, staff_id, booking_id, now) -> tuple:
    """This person's changes that could be undone right now, oldest first (SPEC sections 3 and 7)."""
    rows = conn.execute(
        "SELECT a.* FROM actions a JOIN bookings b ON b.id = a.booking_id "
        "WHERE b.hostel_id = ? AND a.staff_id IS ? AND a.auto = 1 AND a.undo IS NOT NULL "
        "AND a.undone_at IS NULL AND a.tool != 'undo_last_action' ORDER BY a.id",
        (hostel, staff_id))  # fmt: skip
    return tuple(
        {"action_id": row["id"], "booking_id": row["booking_id"], "tool": row["tool"],
         "result": db.decode(row)["result"]}
        for row in rows
        if _age(row["created_at"], now) <= policy.UNDO_MINUTES and booking_id in (None, row["booking_id"])
    )  # fmt: skip


def _undo_facts(conn, hostel, staff_id, entities, matches, foreign, now) -> dict:
    """Which change an undo means. If they named a booking, room, guest or locker, only that one counts."""
    if entities.get("action_id"):  # picked from a list: that one, and the rules still judge who may undo it
        return {"undo_target": _undo_target(conn, hostel, staff_id, None, now, entities["action_id"])}
    named = any(entities.get(k) is not None for k in ("booking_id", "room", "guest_name", "locker"))
    if named and len(matches) != 1:
        return {"undo_unclear": not foreign}
    booking_id = matches[0].id if named else None
    options = _undo_options(conn, hostel, staff_id, booking_id, now)
    return {"undo_target": _undo_target(conn, hostel, staff_id, booking_id, now),
            "undo_choices": len(options), "undo_options": options}  # fmt: skip


def _free_beds(conn, hostel, room, lower_only) -> tuple:
    marks = ", ".join("?" * len(db.CLOSED_STATUSES))
    rows = conn.execute(
        "SELECT d.id, d.number, d.is_lower FROM beds d JOIN rooms r ON r.id = d.room_id "
        "WHERE r.hostel_id = ? AND r.number = ? AND d.id NOT IN (SELECT bb.bed_id FROM booking_beds bb "
        f"JOIN bookings b ON b.id = bb.booking_id WHERE b.status NOT IN ({marks})) ORDER BY d.number",
        (hostel, room, *db.CLOSED_STATUSES))  # fmt: skip
    return tuple((r["number"], r["id"], room) for r in rows if r["is_lower"] or not lower_only)


def gather(conn, read, *, intent, entities, staff_id, group_hostel, text, now) -> policy.View:
    seen = {"chat": "hostel", "group_hostel": group_hostel, "text": text}
    matches, foreign = _bookings(read, group_hostel, intent, entities)
    seen |= {"matches": matches, "foreign_booking": foreign}
    if staff_id is not None:
        made = _recent_changes(conn, "staff_id", staff_id, now)
        seen["staff_changes_today"] = sum(_today(moment, now) for moment in made)
    if intent == "undo":
        seen |= _undo_facts(conn, group_hostel, staff_id, entities, matches, foreign, now)
    if len(matches) != 1:
        return policy.View(**seen)
    booking = matches[0]
    charges = tuple(c for c in booking.charges if _today(c.created_at, now))
    seen["charges_today"] = charges
    seen["auto_total_today"] = sum(c.amount for c in charges if c.auto)
    made = _recent_changes(conn, "booking_id", booking.id, now)
    seen["booking_changes_last_hour"] = sum(
        (now - datetime.fromisoformat(moment)).total_seconds() < 3600 for moment in made
    )
    if intent == "bed_move":
        target = seen["target_bed"] = _target_bed(conn, group_hostel, booking, entities)
        lower = bool(entities.get("wants_lower"))
        if target and not (target.exists and target.free and (target.is_lower or not lower)):
            room = _destination(booking, entities)[0]
            seen["free_beds"] = _free_beds(conn, group_hostel, room, lower)
    if intent == "payment_stuck":
        seen["payment"] = read("get_payment_status", group_hostel, booking.id)
    if intent in ("checkin_diagnose", "early_checkin_approve"):
        seen["checkin"] = read("get_checkin_status", group_hostel, booking.id)
    return policy.View(**seen)


def state(view: policy.View) -> dict:
    """What an approval depends on. If any of it differs at the tap, nothing is carried out."""
    booking = view.matches[0] if len(view.matches) == 1 else None
    return {
        "booking": None if booking is None else {
            "id": booking.id, "status": booking.status, "ota_ref": booking.ota_ref, "hold": booking.hold,
            "beds": [b.bed_id for b in booking.beds], "charges": [c.id for c in booking.charges],
        },
        "target": None if view.target_bed is None else asdict(view.target_bed),
        "checkin": None if view.checkin is None else asdict(view.checkin),
    }  # fmt: skip
