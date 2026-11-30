"""The mock hostel APIs. Plain arguments in, typed results out, and no policy decisions.

Every view that leaves this module carries masked personal data only.
"""

import inspect
from dataclasses import dataclass
from difflib import get_close_matches

from agent import db

# No amount, bed or locker comes near this; anything larger is a mistake and would overflow the database.
LARGEST_NUMBER = 10**12


class ToolError(Exception):
    """Base class: every failure a caller has to handle."""


class NotFound(ToolError):
    pass


class WrongHostel(ToolError):
    pass


class PreconditionFailed(ToolError):
    """The write was not applied. `code` says why, in a form replies and policy can use."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


class UnknownTool(ToolError):
    pass


class BadArguments(ToolError):
    """A missing, invented or wrongly typed argument. Nothing was run."""


class ToolTimeout(ToolError):
    """No answer. The write may or may not have been applied: read before retrying."""


class ToolServerError(ToolError):
    pass


class PartialFailure(ToolError):
    pass


class SchemaError(ToolError):
    """The tool answered in a shape we do not understand. Never guess a value from it."""


@dataclass(frozen=True)
class Call:
    """Who is writing, under which idempotency key, and whether it happened without a human tap."""

    key: str
    staff_id: str
    now: str
    auto: bool


@dataclass(frozen=True)
class Action:
    id: int
    tool: str
    booking_id: str | None
    result: dict
    reversible: bool
    replayed: bool = False


@dataclass(frozen=True)
class Bed:
    bed_id: str
    room: str
    number: int
    is_lower: bool
    room_gender: str
    bed_class: str


@dataclass(frozen=True)
class Locker:
    number: int
    status: str
    resets: int = 0  # how often its code has been reset: the only thing a reset of a healthy locker changes


@dataclass(frozen=True)
class Charge:
    id: int
    amount: int
    reason: str
    auto: bool
    created_at: str


@dataclass(frozen=True)
class Booking:
    id: str
    hostel_id: str
    status: str
    guest_name: str
    guest_gender: str
    checkin_date: str
    checkout_date: str
    ota_ref: str | None
    hold: str | None
    id_status: str
    id_error: str | None
    id_retries: int
    phone_masked: str
    email_masked: str
    id_masked: str
    beds: tuple[Bed, ...]
    lockers: tuple[Locker, ...]
    charges: tuple[Charge, ...]


@dataclass(frozen=True)
class Payment:
    booking_id: str
    booking_status: str
    gateway_status: str
    amount: int
    failure_reason: str | None


@dataclass(frozen=True)
class CheckinStatus:
    booking_id: str
    status: str
    checkin_date: str
    early_checkin_date: str | None
    early_checkin_approved: bool
    blocker: str | None
    approved_by: str | None = None  # the approver's name, only when one is recorded


def _mask(value: str) -> str:
    return "******" + value[-4:]


def _mask_email(value: str) -> str:
    local, _, domain = value.partition("@")
    return f"{local[:1]}***@{domain}"


def _booking_row(conn, hostel_id, booking_id):
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFound(f"no booking {booking_id}")
    if row["hostel_id"] != hostel_id:
        raise WrongHostel(f"{booking_id} is not a booking of this hostel")
    return row


def get_booking(conn, hostel_id: str, booking_id: str) -> Booking:
    """Read one booking: status, beds, lockers, charges and ID upload state."""
    row = _booking_row(conn, hostel_id, booking_id)
    guest = conn.execute("SELECT * FROM guests WHERE id = ?", (row["guest_id"],)).fetchone()
    beds = conn.execute(
        "SELECT d.id, r.number AS room, d.number, d.is_lower, r.gender, r.bed_class FROM booking_beds bb "
        "JOIN beds d ON d.id = bb.bed_id JOIN rooms r ON r.id = d.room_id "
        "WHERE bb.booking_id = ? ORDER BY r.number, d.number",
        (booking_id,),
    )
    lockers = conn.execute(
        "SELECT number, status, resets FROM lockers WHERE booking_id = ? ORDER BY number", (booking_id,)
    )
    charges = conn.execute(
        "SELECT * FROM charges WHERE booking_id = ? AND removed_at IS NULL ORDER BY id", (booking_id,)
    )
    return Booking(
        id=row["id"],
        hostel_id=row["hostel_id"],
        status=row["status"],
        guest_name=guest["name"],
        guest_gender=guest["gender"],
        checkin_date=row["checkin_date"],
        checkout_date=row["checkout_date"],
        ota_ref=row["ota_ref"],
        hold=guest["hold"],
        id_status=guest["id_status"],
        id_error=guest["id_error"],
        id_retries=guest["id_retries"],
        phone_masked=_mask(guest["phone"]),
        email_masked=_mask_email(guest["email"]),
        id_masked=_mask(guest["id_number"]),
        beds=tuple(
            Bed(b["id"], b["room"], b["number"], bool(b["is_lower"]), b["gender"], b["bed_class"])
            for b in beds
        ),
        lockers=tuple(Locker(r["number"], r["status"], r["resets"]) for r in lockers),
        charges=tuple(
            Charge(c["id"], c["amount"], c["reason"], bool(c["auto"]), c["created_at"]) for c in charges
        ),
    )


def _name_matches(query: str, name: str) -> bool:
    wanted = query.lower().replace(".", "").split()
    return bool(wanted) and name.lower().replace(".", "").split()[: len(wanted)] == wanted


def find_booking(
    conn, hostel_id: str, *, booking_id=None, room=None, name=None, locker=None
) -> list[Booking]:
    """All bookings of this hostel matching every given filter.

    A room or name search returns past bookings only when no current one matches.
    """
    if not any([booking_id, room, name, locker]):
        return []
    sql, args = (
        [
            "SELECT b.id, b.status, g.name FROM bookings b JOIN guests g ON g.id = b.guest_id "
            "WHERE b.hostel_id = ?"
        ],
        [hostel_id],
    )
    if booking_id:
        sql.append("AND b.id = ?")
        args.append(str(booking_id).upper())
    if room:
        sql.append(
            "AND b.id IN (SELECT bb.booking_id FROM booking_beds bb JOIN beds d ON d.id = bb.bed_id "
            "JOIN rooms r ON r.id = d.room_id WHERE r.hostel_id = ? AND r.number = ?)"
        )
        args += [hostel_id, str(room)]
    if locker:
        if not str(locker).isdecimal() or len(str(locker)) > 9:
            return []
        sql.append("AND b.id IN (SELECT booking_id FROM lockers WHERE hostel_id = ? AND number = ?)")
        args += [hostel_id, int(locker)]
    rows = conn.execute(" ".join(sql) + " ORDER BY b.id", args).fetchall()
    if name:
        rows = [r for r in rows if _name_matches(str(name), r["name"])]
    if (room or name) and not (booking_id or locker):
        rows = [r for r in rows if r["status"] not in db.CLOSED_STATUSES] or rows
    return [get_booking(conn, hostel_id, r["id"]) for r in rows]


def closest_booking_ids(conn, hostel_id: str, booking_id: str) -> list[str]:
    """Suggestions for a mistyped ID. They are only ever offered, never acted on."""
    rows = conn.execute("SELECT id FROM bookings WHERE hostel_id = ? ORDER BY id", (hostel_id,))
    known = [r["id"] for r in rows]
    return get_close_matches(booking_id.upper(), known, n=3, cutoff=0.7)


def get_payment_status(conn, hostel_id: str, booking_id: str) -> Payment:
    """Ask the payment gateway whether a booking's payment went through."""
    booking = _booking_row(conn, hostel_id, booking_id)
    row = conn.execute("SELECT * FROM payments WHERE booking_id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFound(f"no payment for {booking_id}")
    return Payment(booking_id, booking["status"], row["status"], row["amount"], row["failure_reason"])


def _checkin_blocker(booking, id_status: str) -> str | None:
    if booking["status"] in db.CLOSED_STATUSES:
        return "booking_closed"
    if booking["status"] == "checked_in":
        return "already_checked_in"
    if booking["status"] == "pending":
        return "payment_pending"
    if id_status != "verified":
        return "id_pending"
    requested = booking["early_checkin_date"]
    if requested and requested != booking["checkin_date"]:
        return "wrong_date"
    if not booking["early_checkin_approved"]:
        return "not_approved"
    return None


def get_checkin_status(conn, hostel_id: str, booking_id: str) -> CheckinStatus:
    """Why early check-in (or check-in) is not showing: the first thing that blocks it."""
    row = _booking_row(conn, hostel_id, booking_id)
    guest = conn.execute("SELECT id_status FROM guests WHERE id = ?", (row["guest_id"],)).fetchone()
    approver = conn.execute(
        "SELECT name FROM staff WHERE id = ?", (row["early_checkin_approved_by"],)
    ).fetchone()
    return CheckinStatus(
        booking_id,
        row["status"],
        row["checkin_date"],
        row["early_checkin_date"],
        bool(row["early_checkin_approved"]),
        _checkin_blocker(row, guest["id_status"]),
        approver["name"] if approver else None,
    )


# --- writes ------------------------------------------------------------------------------------
# Each write checks its own preconditions, applies once per idempotency key, and journals how to
# reverse itself. All of it happens in one transaction.


def _apply(conn, tool: str, args: dict, call: Call, change) -> Action:
    """Run `change()` once for `call.key`. `change` returns (booking_id, result, undo or None)."""
    with db.transaction(conn):
        earlier = conn.execute("SELECT * FROM actions WHERE idempotency_key = ?", (call.key,)).fetchone()
        if earlier is not None:
            earlier = db.decode(earlier)
            if (earlier["tool"], earlier["args"]) != (tool, args):
                raise PreconditionFailed("key_reused", "idempotency key belongs to a different write")
            return Action(
                earlier["id"],
                tool,
                earlier["booking_id"],
                earlier["result"],
                earlier["undo"] is not None,
                replayed=True,
            )
        booking_id, result, undo = change()
        action_id = db.insert(
            conn,
            "actions",
            idempotency_key=call.key,
            tool=tool,
            booking_id=booking_id,
            staff_id=call.staff_id,
            auto=call.auto,
            args=args,
            result=result,
            undo=undo,
            created_at=call.now,
        )
    return Action(action_id, tool, booking_id, result, undo is not None)


def _open_booking(conn, hostel_id, booking_id):
    row = _booking_row(conn, hostel_id, booking_id)
    if row["status"] in db.CLOSED_STATUSES:
        raise PreconditionFailed("booking_closed", f"{booking_id} is {row['status']}")
    return row


def _editable_booking(conn, hostel_id, booking_id):
    row = _open_booking(conn, hostel_id, booking_id)
    if row["ota_ref"]:
        raise PreconditionFailed("locked", f"OTA booking {row['ota_ref']} cannot be edited here")
    return row


def _take_bed(conn, hostel_id, booking_id, from_bed, to_bed):
    target = conn.execute(
        "SELECT 1 FROM beds d JOIN rooms r ON r.id = d.room_id WHERE d.id = ? AND r.hostel_id = ?",
        (to_bed, hostel_id),
    ).fetchone()
    if target is None:
        raise PreconditionFailed("no_such_bed", to_bed)
    marks = ", ".join("?" * len(db.CLOSED_STATUSES))
    holder = conn.execute(
        "SELECT 1 FROM booking_beds bb JOIN bookings b ON b.id = bb.booking_id "
        f"WHERE bb.bed_id = ? AND b.status NOT IN ({marks})",
        (to_bed, *db.CLOSED_STATUSES),
    ).fetchone()
    if holder is not None:
        raise PreconditionFailed("bed_taken", to_bed)
    conn.execute(
        "UPDATE booking_beds SET bed_id = ? WHERE booking_id = ? AND bed_id = ?",
        (to_bed, booking_id, from_bed),
    )


def _held_beds(conn, booking_id) -> list[str]:
    rows = conn.execute("SELECT bed_id FROM booking_beds WHERE booking_id = ? ORDER BY bed_id", (booking_id,))
    return [r["bed_id"] for r in rows]


def move_bed(conn, hostel_id, booking_id, to_bed, *, from_bed=None, call: Call) -> Action:
    """Move one bed of a booking to a free bed."""

    def change():
        _editable_booking(conn, hostel_id, booking_id)
        held = _held_beds(conn, booking_id)
        if from_bed is None and len(held) != 1:
            raise PreconditionFailed("from_bed_required", f"booking holds {len(held)} beds")
        source = from_bed or held[0]
        if source not in held:
            raise PreconditionFailed("bed_not_held", source)
        _take_bed(conn, hostel_id, booking_id, source, to_bed)
        result = {"booking_id": booking_id, "from_bed": source, "to_bed": to_bed}
        return booking_id, result, {"from_bed": source, "to_bed": to_bed}

    args = {"booking_id": booking_id, "to_bed": to_bed, "from_bed": from_bed}
    return _apply(conn, "move_bed", args, call, change)


def add_charge(conn, hostel_id, booking_id, amount, reason, *, call: Call) -> Action:
    """Add a charge in whole rupees, with its reason, to one booking."""

    def change():
        _editable_booking(conn, hostel_id, booking_id)
        if type(amount) is not int or amount <= 0:
            raise PreconditionFailed("bad_amount", "a charge is a positive whole number of rupees")
        if not str(reason or "").strip():
            raise PreconditionFailed("no_reason")
        charge_id = db.insert(
            conn,
            "charges",
            booking_id=booking_id,
            amount=amount,
            reason=reason,
            auto=call.auto,
            staff_id=call.staff_id,
            created_at=call.now,
        )
        result = {"booking_id": booking_id, "charge_id": charge_id, "amount": amount, "reason": reason}
        return booking_id, result, {"charge_id": charge_id}

    args = {"booking_id": booking_id, "amount": amount, "reason": reason}
    return _apply(conn, "add_charge", args, call, change)


def reset_locker(conn, hostel_id, number, *, call: Call) -> Action:
    """Reset the code of a locker held by a checked-in guest."""

    def change():
        locker = conn.execute(
            "SELECT * FROM lockers WHERE hostel_id = ? AND number = ?", (hostel_id, number)
        ).fetchone()
        if locker is None:
            raise PreconditionFailed("no_such_locker", str(number))
        if locker["booking_id"] is None:
            raise PreconditionFailed("unassigned", f"locker {number}")
        booking = _booking_row(conn, hostel_id, locker["booking_id"])
        if booking["status"] != "checked_in":
            raise PreconditionFailed("not_checked_in", f"guest is {booking['status']}")
        if locker["status"] in ("battery_dead", "wrong_assignment"):
            raise PreconditionFailed(locker["status"], "a code reset cannot fix this")
        conn.execute("UPDATE lockers SET status = 'ok', resets = resets + 1 WHERE id = ?", (locker["id"],))
        result = {"booking_id": booking["id"], "locker": number, "resets": locker["resets"] + 1}
        return booking["id"], result, None

    return _apply(conn, "reset_locker", {"number": number}, call, change)


CLEARABLE_ID_ERRORS = ("file_too_large", "bad_format", "session_expired")


def retry_id_upload(conn, hostel_id, booking_id, *, call: Call) -> Action:
    """Clear a stuck ID upload so it can be tried again, and report why it failed."""

    def change():
        booking = _open_booking(conn, hostel_id, booking_id)
        guest = conn.execute("SELECT * FROM guests WHERE id = ?", (booking["guest_id"],)).fetchone()
        cause = guest["id_error"]
        if guest["id_status"] != "failed":
            raise PreconditionFailed("nothing_to_retry", f"ID status is {guest['id_status']}")
        if cause in CLEARABLE_ID_ERRORS:
            conn.execute(
                "UPDATE guests SET id_status = 'ready_for_upload', id_error = NULL, "
                "id_retries = id_retries + 1 WHERE id = ?",
                (guest["id"],),
            )
        elif cause == "foreign_id_rejected":
            if guest["id_retries"] >= 1:
                raise PreconditionFailed("retry_limit", "foreign ID already retried once")
            conn.execute("UPDATE guests SET id_retries = id_retries + 1 WHERE id = ?", (guest["id"],))
        else:
            raise PreconditionFailed(cause, "a retry cannot fix this")
        result = {"booking_id": booking_id, "cause": cause, "cleared": cause in CLEARABLE_ID_ERRORS}
        return booking_id, result, None

    return _apply(conn, "retry_id_upload", {"booking_id": booking_id}, call, change)


def reconcile_payment(conn, hostel_id, booking_id, *, call: Call) -> Action:
    """Confirm a pending booking whose payment the gateway has captured."""

    def change():
        _open_booking(conn, hostel_id, booking_id)
        payment = get_payment_status(conn, hostel_id, booking_id)
        if payment.gateway_status != "captured":
            raise PreconditionFailed(f"payment_{payment.gateway_status}", "gateway has not captured it")
        if payment.booking_status != "pending":
            raise PreconditionFailed("nothing_to_reconcile", f"booking is {payment.booking_status}")
        conn.execute("UPDATE bookings SET status = 'confirmed' WHERE id = ?", (booking_id,))
        return booking_id, {"booking_id": booking_id, "status": "confirmed", "amount": payment.amount}, None

    return _apply(conn, "reconcile_payment", {"booking_id": booking_id}, call, change)


def approve_early_checkin(conn, hostel_id, booking_id, *, call: Call) -> Action:
    """Mark early check-in as approved for a booking's arrival date."""

    def change():
        booking = _editable_booking(conn, hostel_id, booking_id)
        blocker = get_checkin_status(conn, hostel_id, booking_id).blocker
        if blocker is None:
            raise PreconditionFailed("already_approved", booking_id)
        if blocker not in ("not_approved", "wrong_date"):
            raise PreconditionFailed(blocker)
        conn.execute(
            "UPDATE bookings SET early_checkin_date = checkin_date, early_checkin_approved = 1, "
            "early_checkin_approved_by = ? WHERE id = ?",
            (call.staff_id, booking_id),
        )
        return booking_id, {"booking_id": booking_id, "date": booking["checkin_date"]}, None

    return _apply(conn, "approve_early_checkin", {"booking_id": booking_id}, call, change)


def find_undo_target(conn, hostel_id, staff_id, *, booking_id=None, action_id=None) -> Action | None:
    """The named action, or this person's latest one that is still in effect. Never skips an entry."""
    sql = [
        "SELECT a.* FROM actions a JOIN bookings b ON b.id = a.booking_id "
        "WHERE b.hostel_id = ? AND a.undone_at IS NULL AND a.tool != 'undo_last_action'"
    ]
    args = [hostel_id]
    if action_id is not None:
        sql.append("AND a.id = ?")
        args.append(action_id)
    else:
        sql.append("AND a.staff_id IS ?")
        args.append(staff_id)
    if booking_id is not None:
        sql.append("AND a.booking_id = ?")
        args.append(booking_id)
    row = conn.execute(" ".join(sql) + " ORDER BY a.id DESC LIMIT 1", args).fetchone()
    if row is None:
        return None
    row = db.decode(row)
    return Action(row["id"], row["tool"], row["booking_id"], row["result"], row["undo"] is not None)


def undo_last_action(conn, hostel_id, *, booking_id=None, action_id=None, call: Call) -> Action:
    """Reverse the latest bed move or charge made through this desk."""

    def change():
        target = find_undo_target(conn, hostel_id, call.staff_id, booking_id=booking_id, action_id=action_id)
        if target is None:
            raise PreconditionFailed("nothing_to_undo")
        if not target.reversible:
            raise PreconditionFailed("not_reversible", target.tool)
        row = conn.execute("SELECT undo FROM actions WHERE id = ?", (target.id,)).fetchone()
        undo = db.decode(row)["undo"]
        _editable_booking(conn, hostel_id, target.booking_id)
        if target.tool == "move_bed":
            if undo["to_bed"] not in _held_beds(conn, target.booking_id):
                raise PreconditionFailed("bed_not_held", "the booking has moved again since")
            _take_bed(conn, hostel_id, target.booking_id, undo["to_bed"], undo["from_bed"])
        else:
            conn.execute(
                "UPDATE charges SET removed_at = ? WHERE id = ? AND removed_at IS NULL",
                (call.now, undo["charge_id"]),
            )
        conn.execute("UPDATE actions SET undone_at = ? WHERE id = ?", (call.now, target.id))
        result = {
            "booking_id": target.booking_id,
            "undone_action": target.id,
            "undone_tool": target.tool,
            "restored": undo,
        }
        return target.booking_id, result, None

    args = {"booking_id": booking_id, "action_id": action_id}
    return _apply(conn, "undo_last_action", args, call, change)


# --- registry ------------------------------------------------------------------------------------

READS = {
    "find_booking": (find_booking, Booking),
    "get_booking": (get_booking, Booking),
    "get_payment_status": (get_payment_status, Payment),
    "get_checkin_status": (get_checkin_status, CheckinStatus),
}
WRITES = {
    name: (function, Action)
    for name, function in [
        ("move_bed", move_bed),
        ("add_charge", add_charge),
        ("reset_locker", reset_locker),
        ("retry_id_upload", retry_id_upload),
        ("reconcile_payment", reconcile_payment),
        ("approve_early_checkin", approve_early_checkin),
        ("undo_last_action", undo_last_action),
    ]
}
REGISTRY = READS | WRITES


def check_args(name: str, args: tuple, kwargs: dict) -> None:
    """Tool arguments are proposed by a model: only the declared names, only text or whole numbers."""
    try:
        bound = inspect.signature(REGISTRY[name][0]).bind(None, *args, **kwargs).arguments
    except TypeError as error:
        raise BadArguments(f"{name}: {error}") from None
    for key, value in list(bound.items())[1:]:  # the first is the connection
        if key == "call":
            good = isinstance(value, Call)
        elif type(value) is int:
            good = abs(value) <= LARGEST_NUMBER
        else:
            good = value is None or (type(value) is str and not any("\ud800" <= c <= "\udfff" for c in value))
        if not good:
            raise BadArguments(f"{name}: {key} has the wrong type")


def check_result(name: str, result):
    expected = REGISTRY[name][1]
    items = result if name == "find_booking" and isinstance(result, list) else [result]
    if (name == "find_booking" and not isinstance(result, list)) or not all(
        isinstance(item, expected) for item in items
    ):
        raise SchemaError(f"{name} returned an unexpected shape")
    return result
