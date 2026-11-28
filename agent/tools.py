"""The mock hostel APIs. Plain arguments in, typed results out, and no policy decisions.

Every view that leaves this module carries masked personal data only.
"""

from dataclasses import dataclass
from difflib import get_close_matches

CLOSED = ("checked_out", "cancelled")


class ToolError(Exception):
    """Base class: every failure a caller has to handle."""


class NotFound(ToolError):
    pass


class WrongHostel(ToolError):
    pass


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
    row = _booking_row(conn, hostel_id, booking_id)
    guest = conn.execute("SELECT * FROM guests WHERE id = ?", (row["guest_id"],)).fetchone()
    beds = conn.execute(
        "SELECT d.id, r.number AS room, d.number, d.is_lower, r.gender, r.bed_class FROM booking_beds bb "
        "JOIN beds d ON d.id = bb.bed_id JOIN rooms r ON r.id = d.room_id "
        "WHERE bb.booking_id = ? ORDER BY r.number, d.number", (booking_id,))
    lockers = conn.execute(
        "SELECT number, status FROM lockers WHERE booking_id = ? ORDER BY number", (booking_id,))
    charges = conn.execute(
        "SELECT * FROM charges WHERE booking_id = ? AND removed_at IS NULL ORDER BY id", (booking_id,))
    return Booking(
        id=row["id"], hostel_id=row["hostel_id"], status=row["status"], guest_name=guest["name"],
        guest_gender=guest["gender"], checkin_date=row["checkin_date"], checkout_date=row["checkout_date"],
        ota_ref=row["ota_ref"], hold=guest["hold"], id_status=guest["id_status"],
        id_error=guest["id_error"], phone_masked=_mask(guest["phone"]),
        email_masked=_mask_email(guest["email"]), id_masked=_mask(guest["id_number"]),
        beds=tuple(Bed(b["id"], b["room"], b["number"], bool(b["is_lower"]), b["gender"], b["bed_class"])
                   for b in beds),
        lockers=tuple(Locker(r["number"], r["status"]) for r in lockers),
        charges=tuple(Charge(c["id"], c["amount"], c["reason"], bool(c["auto"]), c["created_at"])
                      for c in charges),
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
    sql, args = ["SELECT b.id, b.status, g.name FROM bookings b JOIN guests g ON g.id = b.guest_id "
                 "WHERE b.hostel_id = ?"], [hostel_id]
    if booking_id:
        sql.append("AND b.id = ?")
        args.append(str(booking_id).upper())
    if room:
        sql.append("AND b.id IN (SELECT bb.booking_id FROM booking_beds bb JOIN beds d ON d.id = bb.bed_id "
                   "JOIN rooms r ON r.id = d.room_id WHERE r.hostel_id = ? AND r.number = ?)")
        args += [hostel_id, str(room)]
    if locker:
        sql.append("AND b.id IN (SELECT booking_id FROM lockers WHERE hostel_id = ? AND number = ?)")
        args += [hostel_id, int(locker)]
    rows = conn.execute(" ".join(sql) + " ORDER BY b.id", args).fetchall()
    if name:
        rows = [r for r in rows if _name_matches(name, r["name"])]
    if (room or name) and not (booking_id or locker):
        rows = [r for r in rows if r["status"] not in CLOSED] or rows
    return [get_booking(conn, hostel_id, r["id"]) for r in rows]


def closest_booking_ids(conn, hostel_id: str, booking_id: str) -> list[str]:
    """Suggestions for a mistyped ID. They are only ever offered, never acted on."""
    rows = conn.execute("SELECT id FROM bookings WHERE hostel_id = ? ORDER BY id", (hostel_id,))
    known = [r["id"] for r in rows]
    return get_close_matches(booking_id.upper(), known, n=3, cutoff=0.7)


def get_payment_status(conn, hostel_id: str, booking_id: str) -> Payment:
    booking = _booking_row(conn, hostel_id, booking_id)
    row = conn.execute("SELECT * FROM payments WHERE booking_id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFound(f"no payment for {booking_id}")
    return Payment(booking_id, booking["status"], row["status"], row["amount"], row["failure_reason"])


def _checkin_blocker(booking, id_status: str) -> str | None:
    if booking["status"] in CLOSED:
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
    return CheckinStatus(booking_id, row["status"], row["checkin_date"], row["early_checkin_date"],
                         bool(row["early_checkin_approved"]), _checkin_blocker(row, guest["id_status"]))
