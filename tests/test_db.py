import sqlite3

import pytest

from agent import db

TABLES = {
    "staff",
    "hostels",
    "rooms",
    "beds",
    "guests",
    "bookings",
    "booking_beds",
    "payments",
    "charges",
    "lockers",
    "approvals",
    "requests",
    "tool_calls",
    "actions",
    "lessons",
}


@pytest.fixture
def conn():
    connection = db.connect()
    db.init_schema(connection)
    yield connection
    connection.close()


@pytest.fixture
def staffed(conn):
    db.insert(conn, "hostels", id="H1", name="Test Hostel")
    db.insert(conn, "staff", id="u1", telegram_id=1, name="Asha", role="staff", hostel_id="H1")
    return conn


def test_schema_creates_exactly_the_expected_tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    assert {r["name"] for r in rows} == TABLES


def test_request_row_with_tool_calls_round_trips(staffed):
    request_id = db.log_request(
        staffed,
        ts="2026-11-28T10:00:00+05:30",
        hostel_id="H1",
        staff_id="u1",
        raw_text="204 ID fail",
        language="hinglish",
        intent="id_upload_issue",
        entities={"room": "204"},
        missing_fields=[],
        confidence=0.9,
        tier="T1",
        decision="act",
        outcome="resolved",
        turns=1,
        latency_ms=120,
        agent_version="v0",
    )
    db.log_tool_call(staffed, request_id, "get_booking", {"room": "204"}, result={"id": "GS1"})
    db.log_tool_call(staffed, request_id, "retry_id_upload", {"booking_id": "GS1"}, error="timeout")

    row = db.get_request(staffed, request_id)

    assert row["entities"] == {"room": "204"} and row["missing_fields"] == []
    assert row["raw_text"] == "204 ID fail" and row["outcome"] == "resolved"
    first, second = row["tool_calls"]
    assert (first["name"], first["args"], first["result"], first["error"]) == (
        "get_booking",
        {"room": "204"},
        {"id": "GS1"},
        None,
    )
    assert (second["name"], second["result"], second["error"]) == ("retry_id_upload", None, "timeout")


def test_missing_request_reads_as_none(conn):
    assert db.get_request(conn, 999) is None


@pytest.mark.parametrize(
    "table, values",
    [
        ("tool_calls", {"request_id": 999, "name": "x", "args": {}, "ts": "t"}),
        ("rooms", {"id": "H9-1", "hostel_id": "H9", "number": "1", "gender": "male", "bed_class": "6-bed"}),
        ("staff", {"id": "u9", "name": "x", "role": "staff", "hostel_id": "H9"}),
    ],
)
def test_foreign_keys_are_enforced(conn, table, values):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        db.insert(conn, table, **values)


@pytest.mark.parametrize("field, value", [("decision", "done"), ("outcome", "success")])
def test_request_rejects_labels_outside_the_spec(staffed, field, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.log_request(staffed, ts="t", raw_text="x", agent_version="v0", **{field: value})


def test_idempotency_key_is_unique(staffed):
    action = {
        "idempotency_key": "k1",
        "tool": "add_charge",
        "staff_id": "u1",
        "auto": 1,
        "args": {},
        "result": {},
        "created_at": "t",
    }
    db.insert(staffed, "actions", **action)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.insert(staffed, "actions", **action)


def test_transaction_rolls_back_everything_on_error(conn):
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            db.insert(conn, "hostels", id="H1", name="a")
            raise RuntimeError("boom")
    assert conn.execute("SELECT COUNT(*) FROM hostels").fetchone()[0] == 0


def test_outer_failure_also_rolls_back_a_finished_inner_transaction(conn):
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            with db.transaction(conn):
                db.insert(conn, "hostels", id="H1", name="a")
            raise RuntimeError("boom")
    assert conn.execute("SELECT COUNT(*) FROM hostels").fetchone()[0] == 0


def test_file_database_persists_committed_rows(tmp_path):
    path = tmp_path / "w.db"
    first = db.connect(path)
    db.init_schema(first)
    with db.transaction(first):
        db.insert(first, "hostels", id="H1", name="a")
    first.close()
    assert db.connect(path).execute("SELECT name FROM hostels").fetchone()["name"] == "a"
