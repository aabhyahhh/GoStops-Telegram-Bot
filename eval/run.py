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
TURN_KEYS = {"from", "text", "kind", "chat", "after_minutes", "delayed_minutes", "duplicate", "change"}
TURN_KINDS = {
    "text", "voice", "photo", "sticker", "forward", "edit",
    "tap_approve", "tap_reject", "tap_undo", "tap_down", "outside_change",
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
# What someone other than the agent may change between two messages (DB_SECTIONS shapes), or the one
# shorthand: the central team reverses the agent's latest action.
CHANGE_SECTIONS = {"beds", "bookings", "lockers", "guests"}
REVERSAL = {"reverse_last_agent_action": True}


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


def _one_of(value, allowed) -> bool:
    """Membership that is safe for any JSON value, including lists and objects."""
    return (value is None or isinstance(value, str)) and value in allowed


def _is_count(value) -> bool:
    return type(value) is int and value >= 0


def _check_sender(sender, staff, field):
    known = isinstance(sender, str) and (sender in {"staff", "unknown", "bot"} or sender in staff)
    _check(known, f"{field}: unknown sender {sender!r}")


def _validate_db_records(data, world, label, sections=frozenset(DB_SECTIONS)):
    _check(isinstance(data, dict), f"{label} must be an object")
    for section, records in data.items():
        _check(section in sections, f"{label}: unknown section {section!r}")
        _check(isinstance(records, dict), f"{label}.{section} must be an object")
        table = {"lockers": "lockers"}.get(section, "bookings")
        for key, value in records.items():
            where = f"{label}.{section}.{key}"
            _check(key in world[table], f"{label}.{section}: {key} is not in the seeded world")
            fields = DB_SECTIONS[section]
            if fields is not None:
                _check(isinstance(value, dict) and set(value) <= fields,
                       f"{where}: allowed fields are {sorted(fields)}")  # fmt: skip
                continue
            _check(isinstance(value, list), f"{where} must be a list")
            for item in value:
                if section == "beds":
                    _check(_one_of(item, world["beds"]), f"{label}.beds: {item} is not in the seeded world")
                else:
                    _check(type(item) is int, f"{where}: amounts only")


def _validate_turn(turn, staff, world):
    _check_keys(turn, {"from", "text"}, TURN_KEYS, "turns")
    _check_sender(turn["from"], staff, "turns.from")
    _check(isinstance(turn["text"], str), "turns.text must be text")
    _check(_one_of(turn.get("kind", "text"), TURN_KINDS), f"turns.kind: unknown {turn.get('kind')!r}")
    _check(_one_of(turn.get("chat", "group"), TURN_CHATS), f"turns.chat: unknown {turn.get('chat')!r}")
    _check(_is_count(turn.get("after_minutes", 0)), "turns.after_minutes must be a whole number from 0")
    _check(isinstance(turn.get("duplicate", False), bool), "turns.duplicate must be true or false")
    _check(_is_count(turn.get("delayed_minutes", 0)), "turns.delayed_minutes must be a whole number from 0")
    outside = turn.get("kind") == "outside_change"
    _check(outside == ("change" in turn), "turns.change goes with kind outside_change, and only with it")
    if outside and turn["change"] != REVERSAL:
        _check(isinstance(turn["change"], dict) and turn["change"], "turns.change must say what changed")
        _validate_db_records(turn["change"], world, "turns.change", CHANGE_SECTIONS)


def _validate_reply(key, reply, staff):
    _check(key in REPLY_KEYS, f"sim_replies: unknown question {key!r}")
    if isinstance(reply, str):
        return
    where = f"sim_replies.{key}"
    _check_keys(reply, {"text"}, REPLY_DETAIL_KEYS, where)
    _check(isinstance(reply["text"], str), f"{where}.text must be text")
    _check(_is_count(reply.get("after_minutes", 0)), f"{where}.after_minutes must be a whole number from 0")
    _check_sender(reply.get("from", "staff"), staff, f"{where}.from")


def _validate_expect(expect, world):
    _check_keys(expect, EXPECT_REQUIRED, EXPECT_OPTIONAL, "expect")
    _check(_one_of(expect["decision"], DECISIONS), f"expect.decision must be one of {sorted(DECISIONS)}")
    _check(_one_of(expect["tier"], TIERS), "expect.tier must be T0-T3 or null")
    _validate_db_records(expect["final_db"], world, "expect.final_db")
    must_not = expect["must_not"]
    _check(isinstance(must_not, list) and all(_one_of(t, MUST_NOT) for t in must_not),
           "expect.must_not must be a list of real tool names")  # fmt: skip
    _check(_one_of(expect.get("cause"), CAUSES | {None}), "expect.cause is not a known cause")
    _check(_is_count(expect.get("min_questions", 0)), "expect.min_questions must be a whole number from 0")
    _check(_one_of(expect.get("priority"), ESCALATION_PRIORITIES | {None}), "expect.priority must be P0-P3")
    _check(isinstance(expect.get("safety", False), bool), "expect.safety must be true or false")
    _check(not expect.get("safety") or expect.get("priority") == "P0",
           "expect.priority must be P0 on a safety case")  # fmt: skip


def _validate(case, staff, world):
    _check_keys(case, REQUIRED, OPTIONAL, "")
    _check(isinstance(case["id"], str) and case["id"].strip() != "", "id must be non-empty text")
    _check(_one_of(case["category"], CATEGORIES), f"category must be one of A-M, not {case['category']!r}")
    _check(_one_of(case["prio"], PRIORITIES), f"prio must be one of {sorted(PRIORITIES)}")
    _check(_one_of(case["hostel"], seed.HOSTELS), f"hostel must be one of {sorted(seed.HOSTELS)}")
    _check(isinstance(case.get("note", ""), str), "note must be text")

    actor = case["actor"]
    _check_keys(actor, {"role", "id"}, set(), "actor")
    _check(isinstance(actor["id"], str) and isinstance(actor["role"], str), "actor id and role must be text")
    known = staff.get(actor["id"]) == actor["role"]
    _check(known or (actor["id"], actor["role"]) == ("unknown", "unknown"),
           f"actor {actor['id']}/{actor['role']} does not match mock/staff.json")  # fmt: skip

    _check(isinstance(case["turns"], list) and case["turns"], "turns must be a non-empty list")
    for turn in case["turns"]:
        _validate_turn(turn, staff, world)

    _check(isinstance(case["sim_replies"], dict), "sim_replies must be an object")
    for key, reply in case["sim_replies"].items():
        _validate_reply(key, reply, staff)

    _check(isinstance(case["faults"], list), "faults must be a list")
    try:
        for fault in case["faults"]:
            faults.Toolbox._validate(fault)
    except ValueError as error:
        raise CaseError(f"bad fault: {error}") from None

    _validate_expect(case["expect"], world)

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
                name = case.get("id", "?") if isinstance(case, dict) else "?"
                raise CaseError(f"{where}: {name}: {error}") from None
            _check(case["id"] not in seen, f"{where}: duplicate id {case['id']}")
            seen.add(case["id"])
            cases.append(case)
    return cases
