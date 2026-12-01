"""SQLite schema and the few helpers everything else uses.

The connection is in autocommit mode; group writes with `transaction()`, which nests (SAVEPOINT).
"""

import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import count

SCHEMA = """
CREATE TABLE hostels (id TEXT PRIMARY KEY, name TEXT NOT NULL, chat_id INTEGER UNIQUE);
CREATE TABLE staff (
    id TEXT PRIMARY KEY, telegram_id INTEGER UNIQUE, name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('staff', 'approver', 'management')),
    hostel_id TEXT REFERENCES hostels(id)  -- NULL = every hostel (central approver)
);
CREATE TABLE rooms (
    id TEXT PRIMARY KEY, hostel_id TEXT NOT NULL REFERENCES hostels(id), number TEXT NOT NULL,
    gender TEXT NOT NULL CHECK (gender IN ('male', 'female', 'mixed', 'private')),
    bed_class TEXT NOT NULL, UNIQUE (hostel_id, number)
);
CREATE TABLE beds (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL REFERENCES rooms(id), number INTEGER NOT NULL,
    is_lower INTEGER NOT NULL, UNIQUE (room_id, number)
);
CREATE TABLE guests (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, gender TEXT NOT NULL CHECK (gender IN ('male', 'female')),
    phone TEXT NOT NULL, email TEXT NOT NULL, id_number TEXT NOT NULL,
    id_status TEXT NOT NULL CHECK (id_status IN ('verified', 'pending', 'failed', 'ready_for_upload')),
    id_error TEXT, id_retries INTEGER NOT NULL DEFAULT 0,
    hold TEXT CHECK (hold IN ('blacklisted', 'id_mismatch', 'underage'))
);
CREATE TABLE bookings (
    id TEXT PRIMARY KEY, hostel_id TEXT NOT NULL REFERENCES hostels(id),
    guest_id TEXT NOT NULL REFERENCES guests(id),
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'checked_in', 'checked_out', 'cancelled')),
    checkin_date TEXT NOT NULL, checkout_date TEXT NOT NULL, ota_ref TEXT,
    early_checkin_date TEXT, early_checkin_approved INTEGER NOT NULL DEFAULT 0,
    early_checkin_approved_by TEXT REFERENCES staff(id)  -- NULL: not approved, or nobody recorded who
);
CREATE TABLE booking_beds (
    booking_id TEXT NOT NULL REFERENCES bookings(id), bed_id TEXT NOT NULL REFERENCES beds(id),
    PRIMARY KEY (booking_id, bed_id)
);
CREATE TABLE payments (
    id TEXT PRIMARY KEY, booking_id TEXT NOT NULL REFERENCES bookings(id), amount INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('captured', 'failed', 'processing')), failure_reason TEXT
);
CREATE TABLE charges (
    id INTEGER PRIMARY KEY, booking_id TEXT NOT NULL REFERENCES bookings(id), amount INTEGER NOT NULL,
    reason TEXT NOT NULL, auto INTEGER NOT NULL,
    staff_id TEXT REFERENCES staff(id),  -- NULL: the sender was not in the staff map (possible only in v0)
    created_at TEXT NOT NULL, removed_at TEXT
);
CREATE TABLE lockers (
    id TEXT PRIMARY KEY, hostel_id TEXT NOT NULL REFERENCES hostels(id), number INTEGER NOT NULL,
    booking_id TEXT REFERENCES bookings(id),
    status TEXT NOT NULL CHECK (status IN ('ok', 'code_expired', 'battery_dead', 'wrong_assignment')),
    resets INTEGER NOT NULL DEFAULT 0, UNIQUE (hostel_id, number)
);
CREATE TABLE requests (
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL, hostel_id TEXT REFERENCES hostels(id),
    staff_id TEXT REFERENCES staff(id), chat_id INTEGER, message_id INTEGER, update_id INTEGER,
    parent_id INTEGER REFERENCES requests(id), raw_text TEXT NOT NULL, language TEXT, intent TEXT,
    entities TEXT, missing_fields TEXT, confidence REAL, tier TEXT,
    decision TEXT CHECK (decision IN ('ignore', 'ask', 'act', 'confirm', 'escalate', 'refuse')),
    outcome TEXT CHECK (outcome IN ('resolved', 'asked', 'escalated', 'refused', 'ignored', 'failed')),
    reply TEXT, flags TEXT, turns INTEGER, latency_ms INTEGER, agent_version TEXT NOT NULL,
    human_override TEXT, feedback TEXT, error_label TEXT, resolved_at TEXT,
    pending TEXT,  -- a question waiting for its answer (agent/memory.py)
    booking_id TEXT,  -- the one booking this request turned out to be about
    lessons TEXT  -- the approved lessons the model was given for this message (agent/lessons.py)
);
CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id), name TEXT NOT NULL,
    args TEXT NOT NULL, result TEXT, error TEXT, verified INTEGER, ts TEXT NOT NULL
);
-- Every applied write: the idempotency ledger, the undo journal and the source for rate limits.
CREATE TABLE actions (
    id INTEGER PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, tool TEXT NOT NULL,
    booking_id TEXT REFERENCES bookings(id), staff_id TEXT REFERENCES staff(id),
    auto INTEGER NOT NULL, args TEXT NOT NULL, result TEXT NOT NULL, undo TEXT,
    created_at TEXT NOT NULL, undone_at TEXT
);
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id), tool TEXT, args TEXT,
    tier TEXT, priority TEXT NOT NULL, summary TEXT NOT NULL, snapshot TEXT, deadline TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'approved', 'rejected', 'stale')),
    decided_by TEXT REFERENCES staff(id), decided_at TEXT, reason TEXT, created_at TEXT NOT NULL
);
"""

# Kept apart from the log (agent/lessons.py), so that approved lessons outlive the mock world.
LESSONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY, hostel TEXT NOT NULL, room_name TEXT NOT NULL, room TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'rejected', 'rolled_back')),
    source_log TEXT NOT NULL, source_request INTEGER NOT NULL, proposed_by TEXT NOT NULL,
    created_at TEXT NOT NULL, decided_by TEXT, decided_at TEXT
);
"""

JSON_COLUMNS = {
    "entities",
    "missing_fields",
    "flags",
    "args",
    "result",
    "undo",
    "snapshot",
    "pending",
    "lessons",
}

# Bookings in these states hold no bed and accept no change.
CLOSED_STATUSES = ("checked_out", "cancelled")

_savepoints = count()


def connect(path=":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def claim(path) -> sqlite3.Connection | None:
    """A lock held for as long as the returned connection stays open, or None if someone else holds it.

    SQLite releases it when the process ends, even after a crash.
    """
    lock = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        lock.close()
        return None
    return lock


def mark_run(conn: sqlite3.Connection) -> None:
    """Give this log a mark of its own, kept inside the file, so that it is still known after a rename."""
    conn.execute(f"PRAGMA user_version = {secrets.randbelow(2**31 - 1) + 1}")


def run_of(conn: sqlite3.Connection) -> str | None:
    mark = conn.execute("PRAGMA user_version").fetchone()[0]
    return f"run-{mark:08x}" if mark else None


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


@contextmanager
def transaction(conn: sqlite3.Connection):
    name = f"sp{next(_savepoints)}"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield conn
    except BaseException:
        conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
        raise
    conn.execute(f"RELEASE {name}")


def insert(conn: sqlite3.Connection, table: str, **values) -> int:
    """Insert one row. `table` and the keyword names come from code, never from user input."""
    encoded = [
        json.dumps(v, ensure_ascii=False, sort_keys=True) if k in JSON_COLUMNS and v is not None else v
        for k, v in values.items()
    ]
    marks = ", ".join("?" * len(values))
    cursor = conn.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", encoded)
    return cursor.lastrowid


def update(conn: sqlite3.Connection, table: str, row_id: int, **values) -> None:
    encoded = [
        json.dumps(v, ensure_ascii=False, sort_keys=True) if k in JSON_COLUMNS and v is not None else v
        for k, v in values.items()
    ]
    columns = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE {table} SET {columns} WHERE id = ?", (*encoded, row_id))


def decode(row: sqlite3.Row) -> dict:
    return {k: json.loads(row[k]) if k in JSON_COLUMNS and row[k] is not None else row[k] for k in row.keys()}


def log_request(conn: sqlite3.Connection, **fields) -> int:
    return insert(conn, "requests", **fields)


def log_tool_call(conn, request_id, name, args, *, result=None, error=None, verified=None, ts=None) -> int:
    return insert(
        conn,
        "tool_calls",
        request_id=request_id,
        name=name,
        args=args,
        result=result,
        error=error,
        verified=verified,
        ts=ts or datetime.now(UTC).isoformat(),
    )


def get_request(conn: sqlite3.Connection, request_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        return None
    calls = conn.execute("SELECT * FROM tool_calls WHERE request_id = ? ORDER BY id", (request_id,))
    return decode(row) | {"tool_calls": [decode(c) for c in calls]}
