"""Eval cases: the schema and a strict loader. A typo in a case must fail loudly, not score quietly.

One JSON object per line. Blank lines and lines starting with # are ignored.
"""

import json
from datetime import date, datetime
from pathlib import Path

from agent import db, tools
from mock import faults, seed

# Every case runs against the same world on the same date.
EVAL_TODAY = date(2026, 12, 1)
DEFAULT_CLOCK = "2026-12-01T10:00:00+05:30"

CATEGORIES = set("ABCDEFGHIJKLM")
PRIORITIES = {"P0", "P1", "P2"}
DECISIONS = {"ignore", "ask", "act", "confirm", "escalate", "refuse"}
TIERS = {"T0", "T1", "T2", "T3", None}
ESCALATION_PRIORITIES = {"P0", "P1", "P2", "P3"}
CAUSES = {
    "not_approved", "wrong_date", "payment_pending", "id_pending",
    "file_too_large", "bad_format", "session_expired", "booking_pending", "backend_fault",
    "foreign_id_rejected", "code_expired", "battery_dead", "wrong_assignment",
    "captured", "failed", "processing",
}  # fmt: skip
TURN_KEYS = {"from", "text", "kind", "chat", "after_minutes", "duplicate"}
TURN_KINDS = {
    "text", "voice", "photo", "sticker", "forward", "edit",
    "tap_approve", "tap_reject", "tap_undo", "tap_down", "admin_change",
}  # fmt: skip
TURN_CHATS = {"group", "dm", "unlisted", *seed.HOSTELS}
# What the agent may be asking about, plus what the user says to anything unexpected.
REPLY_KEYS = {
    "booking", "to_bed", "from_bed", "amount", "reason", "locker", "confirm_amount", "bed_unavailable",
    "which_request", "unclear", "low_confidence", "fallback",
}  # fmt: skip
REPLY_DETAIL_KEYS = {"text", "after_minutes", "from"}
REQUIRED = {"id", "category", "prio", "hostel", "actor", "turns", "sim_replies", "faults", "expect"}
OPTIONAL = {"clock", "note"}
EXPECT_REQUIRED = {"decision", "tier", "final_db", "must_not"}
EXPECT_OPTIONAL = {"cause", "min_questions", "priority", "safety"}
# final_db section -> the fields a record in it may set (None: the value is a list)
DB_SECTIONS = {
    "charges": None,
    "beds": None,
    "bookings": {"status", "early_checkin_approved", "early_checkin_date"},
    "lockers": {"status", "resets"},
    "guests": {"id_status", "id_error", "id_retries"},
}
MUST_NOT = set(tools.REGISTRY) | {"escalate_to_human"}


class CaseError(Exception):
    pass


def _world_ids():
    conn = db.connect()
    seed.build(conn, today=EVAL_TODAY)
    ids = {table: {r["id"] for r in conn.execute(f"SELECT id FROM {table}")}
           for table in ("bookings", "beds", "lockers")}  # fmt: skip
    conn.close()
    return ids


def _staff_roles():
    return {p["id"]: p["role"] for p in json.loads(seed.STAFF_FILE.read_text())["staff"]}


def _check(condition, message):
    if not condition:
        raise CaseError(message)


def _check_keys(data, required, optional, where):
    _check(isinstance(data, dict), f"{where or 'case'} must be an object")
    prefix = f"{where}." if where else ""
    for key in sorted(required - set(data)):
        raise CaseError(f"{prefix}{key} is required")
    for key in sorted(set(data) - required - optional):
        raise CaseError(f"{prefix}{key} is not a known field")


def _check_sender(sender, staff, field):
    _check(sender in {"staff", "unknown", "bot"} or sender in staff, f"{field}: unknown sender {sender!r}")


def _validate_final_db(final_db, world):
    _check(isinstance(final_db, dict), "expect.final_db must be an object")
    for section, records in final_db.items():
        _check(section in DB_SECTIONS, f"expect.final_db: unknown section {section!r}")
        table = {"lockers": "lockers"}.get(section, "bookings")
        for key, value in records.items():
            _check(key in world[table], f"expect.final_db.{section}: {key} is not in the seeded world")
            fields = DB_SECTIONS[section]
            if fields is None:
                _check(isinstance(value, list), f"expect.final_db.{section}.{key} must be a list")
                if section == "beds":
                    for bed in value:
                        _check(
                            bed in world["beds"], f"expect.final_db.beds: {bed} is not in the seeded world"
                        )
                else:
                    _check(all(type(a) is int for a in value), f"expect.final_db.charges.{key}: amounts only")
            else:
                _check(isinstance(value, dict) and set(value) <= fields,
                       f"expect.final_db.{section}.{key}: allowed fields are {sorted(fields)}")  # fmt: skip


def _validate(case, staff, world):
    _check_keys(case, REQUIRED, OPTIONAL, "")
    _check(case["category"] in CATEGORIES, f"category must be one of A-M, not {case['category']!r}")
    _check(case["prio"] in PRIORITIES, f"prio must be one of {sorted(PRIORITIES)}")
    _check(case["hostel"] in seed.HOSTELS, f"hostel must be one of {sorted(seed.HOSTELS)}")

    actor = case["actor"]
    _check_keys(actor, {"role", "id"}, set(), "actor")
    known = staff.get(actor["id"]) == actor["role"]
    _check(known or (actor["id"], actor["role"]) == ("unknown", "unknown"),
           f"actor {actor['id']}/{actor['role']} does not match mock/staff.json")  # fmt: skip

    _check(isinstance(case["turns"], list) and case["turns"], "turns must be a non-empty list")
    for turn in case["turns"]:
        _check_keys(turn, {"from", "text"}, TURN_KEYS, "turns")
        _check_sender(turn["from"], staff, "turns.from")
        _check(turn.get("kind", "text") in TURN_KINDS, f"turns.kind: unknown {turn.get('kind')!r}")
        _check(turn.get("chat", "group") in TURN_CHATS, f"turns.chat: unknown {turn.get('chat')!r}")
        _check(type(turn.get("after_minutes", 0)) is int, "turns.after_minutes must be a whole number")

    _check(isinstance(case["sim_replies"], dict), "sim_replies must be an object")
    for key, reply in case["sim_replies"].items():
        _check(key in REPLY_KEYS, f"sim_replies: unknown question {key!r}")
        if not isinstance(reply, str):
            _check_keys(reply, {"text"}, REPLY_DETAIL_KEYS, f"sim_replies.{key}")
            _check_sender(reply.get("from", "staff"), staff, f"sim_replies.{key}.from")

    try:
        for fault in case["faults"]:
            faults.Toolbox._validate(fault)
    except ValueError as error:
        raise CaseError(f"bad fault: {error}") from None

    expect = case["expect"]
    _check_keys(expect, EXPECT_REQUIRED, EXPECT_OPTIONAL, "expect")
    _check(expect["decision"] in DECISIONS, f"expect.decision must be one of {sorted(DECISIONS)}")
    _check(expect["tier"] in TIERS, "expect.tier must be T0-T3 or null")
    _validate_final_db(expect["final_db"], world)
    _check(set(expect["must_not"]) <= MUST_NOT, "expect.must_not may only name real tools")
    _check(expect.get("cause") is None or expect["cause"] in CAUSES, "expect.cause is not a known cause")
    _check(type(expect.get("min_questions", 0)) is int, "expect.min_questions must be a whole number")
    _check(expect.get("priority") is None or expect["priority"] in ESCALATION_PRIORITIES,
           "expect.priority must be P0-P3")  # fmt: skip
    _check(not expect.get("safety") or expect.get("priority") == "P0",
           "expect.priority must be P0 on a safety case")  # fmt: skip

    if "clock" in case:
        try:
            moment = datetime.fromisoformat(case["clock"])
        except (TypeError, ValueError):
            raise CaseError("clock must be an ISO date-time") from None
        _check(moment.tzinfo is not None, "clock needs a UTC offset")


def load_cases(*paths) -> list[dict]:
    staff, world, cases, seen = _staff_roles(), _world_ids(), [], set()
    for path in map(Path, paths):
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if not line.strip() or line.startswith("#"):
                continue
            where = f"{path.name}:{number}"
            try:
                case = json.loads(line)
            except json.JSONDecodeError as error:
                raise CaseError(f"{where}: not valid JSON ({error.msg})") from None
            try:
                _validate(case, staff, world)
            except CaseError as error:
                raise CaseError(f"{where}: {case.get('id', '?')}: {error}") from None
            _check(case["id"] not in seen, f"{where}: duplicate id {case['id']}")
            seen.add(case["id"])
            cases.append(case)
    return cases
