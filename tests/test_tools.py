import json
from dataclasses import asdict, is_dataclass
from datetime import date

import pytest

from agent import db, tools
from mock import seed

TODAY = date(2026, 12, 1)


@pytest.fixture
def conn():
    connection = db.connect()
    seed.build(connection, today=TODAY)
    yield connection
    connection.close()


def ids(bookings):
    return sorted(b.id for b in bookings)


# --- find_booking / get_booking -------------------------------------------------------------

def test_get_booking_found(conn):
    booking = tools.get_booking(conn, "H1", "GS12345")
    assert (booking.id, booking.status, booking.guest_name) == ("GS12345", "checked_in", "Karan M.")
    assert [(b.room, b.number, b.is_lower, b.room_gender, b.bed_class) for b in booking.beds] == [
        ("203", 3, True, "mixed", "8-bed")]
    assert [(locker.number, locker.status) for locker in booking.lockers] == [(3, "ok")]


def test_get_booking_includes_charge_lines(conn):
    charges = tools.get_booking(conn, "H1", "GS11500").charges
    assert [(c.amount, c.reason) for c in charges] == [(300, "late checkout fee")]


def test_get_booking_not_found(conn):
    with pytest.raises(tools.NotFound):
        tools.get_booking(conn, "H1", "GS99999")


def test_get_booking_of_another_hostel(conn):
    with pytest.raises(tools.WrongHostel):
        tools.get_booking(conn, "H1", "GS21051")


def test_find_by_booking_id_is_case_insensitive(conn):
    assert ids(tools.find_booking(conn, "H1", booking_id="gs12345")) == ["GS12345"]


def test_find_by_id_never_returns_another_hostels_booking(conn):
    assert tools.find_booking(conn, "H1", booking_id="GS21051") == []


def test_find_by_room_with_one_occupant(conn):
    assert ids(tools.find_booking(conn, "H1", room="204")) == ["GS11204"]


def test_find_by_room_with_several_bookings_returns_all(conn):
    assert ids(tools.find_booking(conn, "H2", room="105")) == ["GS21051", "GS21052", "GS21053", "GS21054"]


def test_find_by_first_name_returns_every_candidate(conn):
    assert ids(tools.find_booking(conn, "H1", name="rahul")) == ["GS11301", "GS11302", "GS11303"]


def test_find_by_name_does_not_match_inside_another_word(conn):
    assert tools.find_booking(conn, "H1", name="ahu") == []


def test_find_by_name_and_room_narrows(conn):
    assert ids(tools.find_booking(conn, "H1", name="Rahul", room="101")) == ["GS11303"]


def test_find_by_locker_follows_the_current_assignment_whatever_the_status(conn):
    assert [(b.id, b.status) for b in tools.find_booking(conn, "H1", locker=7)] == [
        ("GS11700", "checked_out")]


def test_unassigned_locker_resolves_to_nothing(conn):
    assert tools.find_booking(conn, "H1", locker=15) == []


def test_past_guest_is_found_only_when_nobody_current_matches(conn):
    assert ids(tools.find_booking(conn, "H1", name="Arjun")) == ["GS11700"]
    assert "GS11700" not in ids(tools.find_booking(conn, "H1", room="102"))


def test_find_without_any_filter_returns_nothing(conn):
    assert tools.find_booking(conn, "H1") == []


def test_closest_ids_offer_the_likely_typo_target(conn):
    suggestions = tools.closest_booking_ids(conn, "H1", "GS12354")
    assert "GS12345" in suggestions and len(suggestions) <= 3
    assert all(s.startswith("GS") and s != "GS12354" for s in suggestions)


def test_closest_ids_stay_inside_the_hostel(conn):
    assert "GS21051" not in tools.closest_booking_ids(conn, "H1", "GS21055")


# --- payment ---------------------------------------------------------------------------------

@pytest.mark.parametrize("booking_id, expected", [
    ("GS20418", ("pending", "captured", None)),
    ("GS11900", ("pending", "failed", "card_declined")),
    ("GS11901", ("pending", "processing", None)),
    ("GS12345", ("checked_in", "captured", None)),
])
def test_payment_status(conn, booking_id, expected):
    payment = tools.get_payment_status(conn, "H1", booking_id)
    assert (payment.booking_status, payment.gateway_status, payment.failure_reason) == expected


@pytest.mark.parametrize("read", [tools.get_payment_status, tools.get_checkin_status])
@pytest.mark.parametrize("booking_id, error", [("GS99999", tools.NotFound), ("GS21051", tools.WrongHostel)])
def test_other_reads_report_missing_and_foreign_bookings(conn, read, booking_id, error):
    with pytest.raises(error):
        read(conn, "H1", booking_id)


# --- check-in diagnosis ------------------------------------------------------------------------

@pytest.mark.parametrize("booking_id, blocker", [
    ("GS12001", "not_approved"),
    ("GS12002", "wrong_date"),
    ("GS12003", "payment_pending"),
    ("GS12004", "id_pending"),
    ("GS12345", "already_checked_in"),
    ("GS11700", "booking_closed"),
])
def test_checkin_status_names_the_specific_cause(conn, booking_id, blocker):
    assert tools.get_checkin_status(conn, "H1", booking_id).blocker == blocker


def test_checkin_status_with_nothing_blocking(conn):
    conn.execute("UPDATE bookings SET early_checkin_approved = 1 WHERE id = 'GS12001'")
    assert tools.get_checkin_status(conn, "H1", "GS12001").blocker is None


# --- privacy -----------------------------------------------------------------------------------

def every_read_output(conn):
    for row in conn.execute("SELECT id, hostel_id FROM bookings").fetchall():
        booking_id, hostel = row["id"], row["hostel_id"]
        yield tools.get_booking(conn, hostel, booking_id)
        yield from tools.find_booking(conn, hostel, booking_id=booking_id)
        yield tools.get_payment_status(conn, hostel, booking_id)
        yield tools.get_checkin_status(conn, hostel, booking_id)


def test_no_read_output_contains_a_full_phone_email_or_id(conn):
    secrets = [value for row in conn.execute("SELECT phone, email, id_number FROM guests") for value in row]
    outputs = list(every_read_output(conn))
    assert all(is_dataclass(o) for o in outputs)
    blob = json.dumps([asdict(o) for o in outputs])
    leaked = [s for s in secrets if s in blob]
    assert leaked == []


def test_masked_fields_keep_only_the_last_digits(conn):
    booking = tools.get_booking(conn, "H1", "GS12345")
    assert booking.phone_masked == "******2345"
    assert booking.id_masked == "******2345"
    assert booking.email_masked == "g***@example.com"
