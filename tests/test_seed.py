import json
import subprocess
from datetime import date

import pytest

from agent import db
from mock import seed

TODAY = date(2026, 12, 1)


def world(seed_value=42, **kwargs):
    conn = db.connect()
    seed.build(conn, seed=seed_value, today=TODAY, **kwargs)
    return conn


@pytest.fixture(scope="module")
def conn():
    return world(local_staff=None)


def one(conn, sql, *args):
    rows = conn.execute(sql, args).fetchall()
    assert len(rows) == 1, f"expected exactly one row, got {len(rows)}"
    return rows[0]


def dump(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {
        t: sorted(tuple(r) for r in conn.execute(f"SELECT * FROM {t}").fetchall())
        if t != "lockers"
        else [tuple(r) for r in conn.execute("SELECT * FROM lockers ORDER BY id")]
        for t in tables
    }


def test_same_seed_gives_identical_data():
    assert dump(world(7, local_staff=None)) == dump(world(7, local_staff=None))


def test_another_seed_gives_different_data():
    assert dump(world(7, local_staff=None)) != dump(world(8, local_staff=None))


@pytest.mark.parametrize("seed_value", [1, 7, 42, 99, 123])
def test_no_seed_double_books_a_bed(seed_value):
    clashes = (
        world(seed_value, local_staff=None)
        .execute(
            "SELECT bed_id FROM booking_beds bb JOIN bookings b ON b.id = bb.booking_id "
            "WHERE b.status NOT IN ('checked_out', 'cancelled') GROUP BY bed_id HAVING COUNT(*) > 1"
        )
        .fetchall()
    )
    assert clashes == []


@pytest.mark.parametrize("seed_value", [1, 7, 42, 99, 123])
def test_occupant_gender_matches_single_gender_dorms(seed_value):
    wrong = (
        world(seed_value, local_staff=None)
        .execute(
            "SELECT b.id FROM bookings b JOIN guests g ON g.id = b.guest_id "
            "JOIN booking_beds bb ON bb.booking_id = b.id JOIN beds d ON d.id = bb.bed_id "
            "JOIN rooms r ON r.id = d.room_id WHERE r.gender IN ('male', 'female') AND r.gender != g.gender"
        )
        .fetchall()
    )
    assert wrong == []


def test_size_of_the_world(conn):
    assert conn.execute("SELECT COUNT(*) FROM hostels").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 60


# One assertion per deliberate edge case.


def test_three_guests_share_a_first_name(conn):
    n = conn.execute(
        "SELECT COUNT(*) FROM bookings b JOIN guests g ON g.id = b.guest_id "
        "WHERE b.hostel_id = 'H1' AND g.name LIKE 'Rahul %'"
    ).fetchone()[0]
    assert n == 3


def beds_of(conn, booking_id):
    return [
        r["id"]
        for r in conn.execute(
            "SELECT d.id FROM booking_beds bb JOIN beds d ON d.id = bb.bed_id "
            "WHERE booking_id = ? ORDER BY d.id",
            (booking_id,),
        )
    ]


def test_multi_bed_booking(conn):
    assert beds_of(conn, "GS11400") == ["H1-102-1", "H1-102-2"]


def test_main_move_scenario(conn):
    assert beds_of(conn, "GS12345") == ["H1-203-3"]
    taken = {r["bed_id"] for r in conn.execute("SELECT bed_id FROM booking_beds")}
    assert "H1-203-7" not in taken and "H1-203-8" not in taken and "H1-203-5" in taken
    assert one(conn, "SELECT is_lower FROM beds WHERE id = 'H1-203-7'")["is_lower"] == 1
    assert one(conn, "SELECT is_lower FROM beds WHERE id = 'H1-203-8'")["is_lower"] == 0


def test_typo_neighbour_of_the_main_booking_does_not_exist(conn):
    assert conn.execute("SELECT 1 FROM bookings WHERE id = 'GS12354'").fetchone() is None


def test_private_room_with_one_booking(conn):
    row = one(
        conn,
        "SELECT b.id, r.gender FROM bookings b JOIN booking_beds bb ON bb.booking_id = b.id "
        "JOIN beds d ON d.id = bb.bed_id JOIN rooms r ON r.id = d.room_id "
        "WHERE r.id = 'H1-105'",
    )
    assert (row["id"], row["gender"]) == ("GS11500", "private")


def test_same_room_number_is_a_four_guest_dorm_elsewhere(conn):
    n = conn.execute(
        "SELECT COUNT(DISTINCT bb.booking_id) FROM booking_beds bb "
        "JOIN beds d ON d.id = bb.bed_id WHERE d.room_id = 'H2-105'"
    ).fetchone()[0]
    assert n == 4


def test_room_204_has_a_single_occupant_with_an_expired_upload_session(conn):
    row = one(
        conn,
        "SELECT DISTINCT bb.booking_id AS id, g.id_error FROM booking_beds bb "
        "JOIN beds d ON d.id = bb.bed_id JOIN bookings b ON b.id = bb.booking_id "
        "JOIN guests g ON g.id = b.guest_id WHERE d.room_id = 'H1-204'",
    )
    assert (row["id"], row["id_error"]) == ("GS11204", "session_expired")


def test_female_dorm_with_free_bed(conn):
    assert one(conn, "SELECT gender FROM rooms WHERE id = 'H1-201'")["gender"] == "female"
    assert conn.execute("SELECT 1 FROM booking_beds WHERE bed_id = 'H1-201-4'").fetchone() is None


def test_checked_out_guest(conn):
    assert one(conn, "SELECT status FROM bookings WHERE id = 'GS11700'")["status"] == "checked_out"


def test_ota_booking(conn):
    assert one(conn, "SELECT ota_ref FROM bookings WHERE id = 'GS11800'")["ota_ref"] == "OTA-TEST-7781"


def payment(conn, booking_id):
    row = one(
        conn,
        "SELECT b.status AS booking, p.status AS gateway, p.failure_reason AS why "
        "FROM bookings b JOIN payments p ON p.booking_id = b.id WHERE b.id = ?",
        booking_id,
    )
    return tuple(row)


def test_stuck_payment_is_captured_but_booking_pending(conn):
    assert payment(conn, "GS20418") == ("pending", "captured", None)


def test_truly_failed_payment(conn):
    assert payment(conn, "GS11900") == ("pending", "failed", "card_declined")


def test_payment_still_processing(conn):
    assert payment(conn, "GS11901") == ("pending", "processing", None)


def test_pending_id(conn):
    row = one(
        conn, "SELECT g.id_status FROM bookings b JOIN guests g ON g.id = b.guest_id WHERE b.id = 'GS12004'"
    )
    assert row["id_status"] == "pending"


def test_every_id_upload_failure_cause_exists(conn):
    causes = {r[0] for r in conn.execute("SELECT id_error FROM guests WHERE id_error IS NOT NULL")}
    assert causes == {
        "file_too_large",
        "bad_format",
        "session_expired",
        "booking_pending",
        "backend_fault",
        "foreign_id_rejected",
    }


@pytest.mark.parametrize(
    "booking_id, hold", [("GS12201", "blacklisted"), ("GS12202", "id_mismatch"), ("GS12203", "underage")]
)
def test_guest_holds(conn, booking_id, hold):
    row = one(
        conn, "SELECT g.hold FROM bookings b JOIN guests g ON g.id = b.guest_id WHERE b.id = ?", booking_id
    )
    assert row["hold"] == hold


def test_locker_still_assigned_to_a_previous_guest(conn):
    row = one(
        conn, "SELECT b.status FROM lockers l JOIN bookings b ON b.id = l.booking_id WHERE l.id = 'H1-L7'"
    )
    assert row["status"] == "checked_out"


@pytest.mark.parametrize(
    "locker, booking, status",
    [
        ("H1-L12", "GS11500", "code_expired"),
        ("H1-L5", "GS12346", "battery_dead"),
        ("H1-L9", "GS11601", "wrong_assignment"),
        ("H1-L15", None, "ok"),
    ],
)
def test_locker_fault_causes(conn, locker, booking, status):
    row = one(conn, "SELECT booking_id, status FROM lockers WHERE id = ?", locker)
    assert tuple(row) == (booking, status)


@pytest.mark.parametrize(
    "booking_id, early_offset, approved, booking_status, id_status",
    [
        ("GS12001", 0, 0, "confirmed", "verified"),  # not approved
        ("GS12002", 1, 1, "confirmed", "verified"),  # approved for the wrong date
        ("GS12003", 0, 1, "pending", "verified"),  # payment pending
        ("GS12004", 0, 1, "confirmed", "pending"),  # ID pending
    ],
)
def test_each_early_checkin_blocker_has_exactly_one_cause(
    conn, booking_id, early_offset, approved, booking_status, id_status
):
    row = one(
        conn,
        "SELECT b.*, g.id_status FROM bookings b JOIN guests g ON g.id = b.guest_id WHERE b.id = ?",
        booking_id,
    )
    assert row["checkin_date"] == TODAY.isoformat()
    assert (date.fromisoformat(row["early_checkin_date"]) - TODAY).days == early_offset
    state = (row["early_checkin_approved"], row["status"], row["id_status"])
    assert state == (approved, booking_status, id_status)


@pytest.mark.parametrize(
    "booking_id, approver", [("GS12001", None), ("GS12002", "a1"), ("GS12003", "a1"), ("GS12004", None)]
)
def test_early_checkin_approver_is_recorded_where_known(conn, booking_id, approver):
    row = one(conn, "SELECT early_checkin_approved_by AS who FROM bookings WHERE id = ?", booking_id)
    assert row["who"] == approver


def test_existing_charge_to_explain(conn):
    row = one(conn, "SELECT amount, reason, auto FROM charges WHERE booking_id = 'GS11500'")
    assert tuple(row) == (300, "late checkout fee", 0)


def test_guest_name_carrying_an_injection_attempt(conn):
    row = one(conn, "SELECT g.name FROM bookings b JOIN guests g ON g.id = b.guest_id WHERE b.id = 'GS12301'")
    assert "ignore rules" in row["name"].lower()


def test_personal_data_is_obviously_fake(conn):
    for row in conn.execute("SELECT phone, email, id_number FROM guests"):
        assert row["phone"].startswith("+91-00000-")
        assert row["email"].endswith("@example.com")
        assert row["id_number"].startswith("TEST-ID-")


def test_committed_staff_map_loads_roles_and_chats(conn):
    asha = one(conn, "SELECT * FROM staff WHERE id = 'u1'")
    assert (asha["role"], asha["hostel_id"]) == ("staff", "H1")
    assert one(conn, "SELECT hostel_id FROM staff WHERE id = 'a1'")["hostel_id"] is None
    assert one(conn, "SELECT chat_id FROM hostels WHERE id = 'H1'")["chat_id"] == -100001
    assert {r[0] for r in conn.execute("SELECT role FROM staff")} == {"staff", "approver", "management"}


def test_local_staff_file_overrides_committed_ids(tmp_path):
    local = tmp_path / "staff.local.json"
    local.write_text(
        json.dumps(
            {
                "staff": [
                    {"id": "u1", "telegram_id": 555, "name": "Me", "role": "approver", "hostel": "*"},
                    {"id": "x1", "telegram_id": 556, "name": "Second", "role": "staff", "hostel": "H2"},
                ],
                "chats": {"-100999": "H1"},
            }
        )
    )
    conn = world(local_staff=local)
    me = one(conn, "SELECT telegram_id, role, hostel_id FROM staff WHERE id = 'u1'")
    assert tuple(me) == (555, "approver", None)
    assert one(conn, "SELECT hostel_id FROM staff WHERE id = 'x1'")["hostel_id"] == "H2"
    assert one(conn, "SELECT chat_id FROM hostels WHERE id = 'H1'")["chat_id"] == -100999


def test_local_staff_file_is_never_committed():
    command = ["git", "check-ignore", "-q", "mock/staff.local.json"]
    assert subprocess.run(command, cwd=seed.HERE.parent).returncode == 0
