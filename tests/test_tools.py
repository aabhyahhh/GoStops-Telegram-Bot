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
        ("203", 3, True, "mixed", "8-bed")
    ]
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
        ("GS11700", "checked_out")
    ]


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


@pytest.mark.parametrize(
    "booking_id, expected",
    [
        ("GS20418", ("pending", "captured", None)),
        ("GS11900", ("pending", "failed", "card_declined")),
        ("GS11901", ("pending", "processing", None)),
        ("GS12345", ("checked_in", "captured", None)),
    ],
)
def test_payment_status(conn, booking_id, expected):
    payment = tools.get_payment_status(conn, "H1", booking_id)
    assert (payment.booking_status, payment.gateway_status, payment.failure_reason) == expected


@pytest.mark.parametrize("read", [tools.get_payment_status, tools.get_checkin_status])
@pytest.mark.parametrize("booking_id, error", [("GS99999", tools.NotFound), ("GS21051", tools.WrongHostel)])
def test_other_reads_report_missing_and_foreign_bookings(conn, read, booking_id, error):
    with pytest.raises(error):
        read(conn, "H1", booking_id)


# --- check-in diagnosis ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "booking_id, blocker",
    [
        ("GS12001", "not_approved"),
        ("GS12002", "wrong_date"),
        ("GS12003", "payment_pending"),
        ("GS12004", "id_pending"),
        ("GS12345", "already_checked_in"),
        ("GS11700", "booking_closed"),
    ],
)
def test_checkin_status_names_the_specific_cause(conn, booking_id, blocker):
    assert tools.get_checkin_status(conn, "H1", booking_id).blocker == blocker


def test_checkin_status_with_nothing_blocking(conn):
    conn.execute("UPDATE bookings SET early_checkin_approved = 1 WHERE id = 'GS12001'")
    assert tools.get_checkin_status(conn, "H1", "GS12001").blocker is None


@pytest.mark.parametrize(
    "booking_id, approved, by",
    [
        ("GS12001", False, None),  # nobody has approved it
        ("GS12002", True, "Ops Lead"),
        ("GS12004", True, None),  # approved, but nobody recorded who: must never be guessed
    ],
)
def test_checkin_status_says_who_approved_only_when_it_is_recorded(conn, booking_id, approved, by):
    status = tools.get_checkin_status(conn, "H1", booking_id)
    assert (status.early_checkin_approved, status.approved_by) == (approved, by)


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


# --- write tools -------------------------------------------------------------------------------


def call(key="k1", staff_id="u1", auto=True, now="2026-12-01T10:00:00+05:30"):
    return tools.Call(key=key, staff_id=staff_id, now=now, auto=auto)


def snapshot(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}


def beds_of(conn, booking_id):
    return [b.bed_id for b in tools.get_booking(conn, "H1", booking_id).beds]


def locker(conn, locker_id):
    return tuple(conn.execute("SELECT status, resets FROM lockers WHERE id = ?", (locker_id,)).fetchone())


def guest_id_state(conn, booking_id):
    return tuple(
        conn.execute(
            "SELECT g.id_status, g.id_error, g.id_retries FROM guests g JOIN bookings b ON b.guest_id = g.id "
            "WHERE b.id = ?",
            (booking_id,),
        ).fetchone()
    )


def test_move_bed(conn):
    action = tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call())
    assert beds_of(conn, "GS12345") == ["H1-203-7"]
    assert action.result == {"booking_id": "GS12345", "from_bed": "H1-203-3", "to_bed": "H1-203-7"}
    assert action.reversible and not action.replayed


def test_move_one_bed_of_a_multi_bed_booking(conn):
    tools.move_bed(conn, "H1", "GS11400", "H1-102-3", from_bed="H1-102-2", call=call())
    assert beds_of(conn, "GS11400") == ["H1-102-1", "H1-102-3"]


def test_add_charge(conn):
    action = tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call())
    charges = tools.get_booking(conn, "H1", "GS11500").charges
    assert [(c.amount, c.reason, c.auto) for c in charges][-1] == (200, "towel", True)
    assert action.result["charge_id"] == charges[-1].id and action.reversible


def test_charge_added_after_an_approver_tap_is_not_counted_as_auto(conn):
    tools.add_charge(conn, "H1", "GS11500", 900, "damage", call=call(auto=False, staff_id="a1"))
    assert tools.get_booking(conn, "H1", "GS11500").charges[-1].auto is False


def test_reset_locker(conn):
    action = tools.reset_locker(conn, "H1", 12, call=call())
    assert locker(conn, "H1-L12") == ("ok", 1)
    assert action.booking_id == "GS11500" and not action.reversible


@pytest.mark.parametrize(
    "booking_id, cause",
    [("GS11204", "session_expired"), ("GS11301", "bad_format"), ("GS12101", "file_too_large")],
)
def test_retry_id_upload_clears_a_stuck_upload_and_names_the_cause(conn, booking_id, cause):
    action = tools.retry_id_upload(conn, "H1", booking_id, call=call())
    assert action.result == {"booking_id": booking_id, "cause": cause, "cleared": True}
    assert guest_id_state(conn, booking_id) == ("ready_for_upload", None, 1)


def test_foreign_id_can_be_retried_once_and_stays_failed(conn):
    action = tools.retry_id_upload(conn, "H1", "GS12104", call=call("k1"))
    assert action.result == {"booking_id": "GS12104", "cause": "foreign_id_rejected", "cleared": False}
    assert guest_id_state(conn, "GS12104") == ("failed", "foreign_id_rejected", 1)
    assert tools.get_booking(conn, "H1", "GS12104").id_retries == 1
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.retry_id_upload(conn, "H1", "GS12104", call=call("k2"))
    assert failure.value.code == "retry_limit"


def test_reconcile_a_captured_payment(conn):
    tools.reconcile_payment(conn, "H1", "GS20418", call=call())
    assert tools.get_booking(conn, "H1", "GS20418").status == "confirmed"


def test_approve_early_checkin(conn):
    tools.approve_early_checkin(conn, "H1", "GS12001", call=call(staff_id="a1", auto=False))
    status = tools.get_checkin_status(conn, "H1", "GS12001")
    assert (status.early_checkin_approved, status.blocker, status.approved_by) == (True, None, "Ops Lead")


WRITE_FAILURES = {
    "move: occupied bed": (
        lambda c: tools.move_bed(c, "H1", "GS12345", "H1-203-5", call=call()),
        "bed_taken",
    ),
    "move: own bed": (lambda c: tools.move_bed(c, "H1", "GS12345", "H1-203-3", call=call()), "bed_taken"),
    "move: no such bed": (
        lambda c: tools.move_bed(c, "H1", "GS12345", "H1-203-99", call=call()),
        "no_such_bed",
    ),
    "move: other hostel's bed": (
        lambda c: tools.move_bed(c, "H1", "GS12345", "H2-204-1", call=call()),
        "no_such_bed",
    ),
    "move: which bed?": (
        lambda c: tools.move_bed(c, "H1", "GS11400", "H1-102-3", call=call()),
        "from_bed_required",
    ),
    "move: bed not held": (
        lambda c: tools.move_bed(c, "H1", "GS12345", "H1-203-7", from_bed="H1-203-4", call=call()),
        "bed_not_held",
    ),
    "move: checked out": (
        lambda c: tools.move_bed(c, "H1", "GS11700", "H1-104-1", call=call()),
        "booking_closed",
    ),
    "move: OTA locked": (lambda c: tools.move_bed(c, "H1", "GS11800", "H1-104-1", call=call()), "locked"),
    "charge: checked out": (
        lambda c: tools.add_charge(c, "H1", "GS11700", 100, "x", call=call()),
        "booking_closed",
    ),
    "charge: OTA locked": (lambda c: tools.add_charge(c, "H1", "GS11800", 100, "x", call=call()), "locked"),
    "charge: zero": (lambda c: tools.add_charge(c, "H1", "GS11500", 0, "x", call=call()), "bad_amount"),
    "charge: negative": (
        lambda c: tools.add_charge(c, "H1", "GS11500", -200, "x", call=call()),
        "bad_amount",
    ),
    "charge: not a whole number": (
        lambda c: tools.add_charge(c, "H1", "GS11500", "200", "x", call=call()),
        "bad_amount",
    ),
    "charge: no reason": (
        lambda c: tools.add_charge(c, "H1", "GS11500", 100, "  ", call=call()),
        "no_reason",
    ),
    "locker: unknown": (lambda c: tools.reset_locker(c, "H1", 99, call=call()), "no_such_locker"),
    "locker: unassigned": (lambda c: tools.reset_locker(c, "H1", 15, call=call()), "unassigned"),
    "locker: previous guest": (lambda c: tools.reset_locker(c, "H1", 7, call=call()), "not_checked_in"),
    "locker: not arrived": (lambda c: tools.reset_locker(c, "H1", 2, call=call()), "not_checked_in"),
    "locker: dead battery": (lambda c: tools.reset_locker(c, "H1", 5, call=call()), "battery_dead"),
    "locker: wrong assignment": (lambda c: tools.reset_locker(c, "H1", 9, call=call()), "wrong_assignment"),
    "id: nothing stuck": (
        lambda c: tools.retry_id_upload(c, "H1", "GS12345", call=call()),
        "nothing_to_retry",
    ),
    "id: booking pending": (
        lambda c: tools.retry_id_upload(c, "H1", "GS12102", call=call()),
        "booking_pending",
    ),
    "id: backend fault": (lambda c: tools.retry_id_upload(c, "H1", "GS12103", call=call()), "backend_fault"),
    "pay: failed": (lambda c: tools.reconcile_payment(c, "H1", "GS11900", call=call()), "payment_failed"),
    "pay: processing": (
        lambda c: tools.reconcile_payment(c, "H1", "GS11901", call=call()),
        "payment_processing",
    ),
    "pay: nothing pending": (
        lambda c: tools.reconcile_payment(c, "H1", "GS12345", call=call()),
        "nothing_to_reconcile",
    ),
    "early: payment pending": (
        lambda c: tools.approve_early_checkin(c, "H1", "GS12003", call=call()),
        "payment_pending",
    ),
    "early: id pending": (
        lambda c: tools.approve_early_checkin(c, "H1", "GS12004", call=call()),
        "id_pending",
    ),
    "early: checked in": (
        lambda c: tools.approve_early_checkin(c, "H1", "GS12345", call=call()),
        "already_checked_in",
    ),
}


@pytest.mark.parametrize("name", WRITE_FAILURES)
def test_each_failed_precondition_changes_nothing(conn, name):
    run, code = WRITE_FAILURES[name]
    before = snapshot(conn)
    with pytest.raises(tools.PreconditionFailed) as failure:
        run(conn)
    assert failure.value.code == code
    assert snapshot(conn) == before


@pytest.mark.parametrize(
    "write",
    [
        lambda c: tools.move_bed(c, "H1", "GS21051", "H1-104-1", call=call()),
        lambda c: tools.add_charge(c, "H1", "GS21051", 100, "x", call=call()),
        lambda c: tools.retry_id_upload(c, "H1", "GS21051", call=call()),
        lambda c: tools.reconcile_payment(c, "H1", "GS21051", call=call()),
        lambda c: tools.approve_early_checkin(c, "H1", "GS21051", call=call()),
    ],
)
def test_no_write_reaches_another_hostels_booking(conn, write):
    before = snapshot(conn)
    with pytest.raises(tools.WrongHostel):
        write(conn)
    assert snapshot(conn) == before


def test_an_early_checkin_that_is_already_approved_is_not_written_again(conn):
    tools.approve_early_checkin(conn, "H1", "GS12001", call=call("k1", "a1"))
    before = snapshot(conn)
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.approve_early_checkin(conn, "H1", "GS12001", call=call("k2", "a1"))
    assert failure.value.code == "already_approved"
    assert snapshot(conn) == before


# --- idempotency -------------------------------------------------------------------------------

REPEATABLE = {
    "move_bed": lambda c: tools.move_bed(c, "H1", "GS12345", "H1-203-7", call=call()),
    "add_charge": lambda c: tools.add_charge(c, "H1", "GS11500", 200, "towel", call=call()),
    "reset_locker": lambda c: tools.reset_locker(c, "H1", 12, call=call()),
    "retry_id_upload": lambda c: tools.retry_id_upload(c, "H1", "GS11204", call=call()),
    "reconcile_payment": lambda c: tools.reconcile_payment(c, "H1", "GS20418", call=call()),
    "approve_early_checkin": lambda c: tools.approve_early_checkin(c, "H1", "GS12001", call=call()),
}


@pytest.mark.parametrize("name", REPEATABLE)
def test_same_key_applies_once(conn, name):
    first = REPEATABLE[name](conn)
    after_first = snapshot(conn)
    second = REPEATABLE[name](conn)
    assert snapshot(conn) == after_first
    assert second.replayed and (second.id, second.result) == (first.id, first.result)


def test_a_key_cannot_be_reused_for_a_different_write(conn):
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call())
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.add_charge(conn, "H1", "GS11500", 300, "towel", call=call())
    assert failure.value.code == "key_reused"


def test_a_new_key_is_a_new_write(conn):
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k1"))
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k2"))
    assert [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges] == [300, 200, 200]


# --- undo ----------------------------------------------------------------------------------------


def test_undo_a_bed_move_restores_the_bed(conn):
    tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("k1"))
    undone = tools.undo_last_action(conn, "H1", call=call("k2"))
    assert beds_of(conn, "GS12345") == ["H1-203-3"]
    assert undone.result["undone_tool"] == "move_bed" and not undone.reversible


def test_undo_a_charge_removes_it_from_the_bill(conn):
    before = tools.get_booking(conn, "H1", "GS11500").charges
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k1"))
    tools.undo_last_action(conn, "H1", call=call("k2"))
    assert tools.get_booking(conn, "H1", "GS11500").charges == before


def test_undo_picks_the_callers_own_latest_action(conn):
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k1", "u1"))
    tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("k2", "u4"))
    tools.undo_last_action(conn, "H1", call=call("k3", "u1"))
    assert beds_of(conn, "GS12345") == ["H1-203-7"]
    assert [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges] == [300]


def test_undo_can_name_a_booking_or_a_specific_action(conn):
    move = tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("k1"))
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k2"))
    assert tools.find_undo_target(conn, "H1", "u1", booking_id="GS12345").id == move.id
    tools.undo_last_action(conn, "H1", action_id=move.id, call=call("k3", "a1"))
    assert beds_of(conn, "GS12345") == ["H1-203-3"]


def test_undo_twice_with_new_keys_goes_one_step_further_back_not_twice_on_one(conn):
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k1"))
    tools.undo_last_action(conn, "H1", call=call("k2"))
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.undo_last_action(conn, "H1", call=call("k3"))
    assert failure.value.code == "nothing_to_undo"


def test_undo_same_key_applies_once(conn):
    tools.add_charge(conn, "H1", "GS11500", 100, "a", call=call("k1"))
    tools.add_charge(conn, "H1", "GS11500", 200, "b", call=call("k2"))
    tools.undo_last_action(conn, "H1", call=call("undo"))
    again = tools.undo_last_action(conn, "H1", call=call("undo"))
    assert again.replayed
    assert [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges] == [300, 100]


def test_undo_of_a_non_reversible_action_is_refused_and_does_not_skip_to_an_older_one(conn):
    tools.add_charge(conn, "H1", "GS11500", 200, "towel", call=call("k1"))
    tools.reset_locker(conn, "H1", 12, call=call("k2"))
    before = snapshot(conn)
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.undo_last_action(conn, "H1", call=call("k3"))
    assert failure.value.code == "not_reversible"
    assert snapshot(conn) == before


def test_undo_is_refused_when_the_old_bed_has_been_taken(conn):
    tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("k1", "u1"))
    tools.move_bed(conn, "H1", "GS12346", "H1-203-3", call=call("k2", "u4"))
    before = snapshot(conn)
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.undo_last_action(conn, "H1", call=call("k3", "u1"))
    assert failure.value.code == "bed_taken"
    assert snapshot(conn) == before


def test_undo_cannot_reach_another_hostels_action(conn):
    move = tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("k1"))
    with pytest.raises(tools.PreconditionFailed) as failure:
        tools.undo_last_action(conn, "H2", action_id=move.id, call=call("k2", "a1"))
    assert failure.value.code == "nothing_to_undo"


# --- least privilege -------------------------------------------------------------------------------


def test_there_is_no_tool_that_lowers_a_bill_or_ends_a_stay():
    public = {name for name in dir(tools) if not name.startswith("_") and callable(getattr(tools, name))}
    banned = ("refund", "cancel", "discount", "waive")
    assert [name for name in public if any(word in name.lower() for word in banned)] == []
