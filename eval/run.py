"""Eval cases: the schema, a strict loader, and checks over the dev and held-out sets as a whole.

A typo in a case must fail loudly, not score quietly.

One JSON object per line. Blank lines and lines starting with # are ignored.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from agent import core, db, lessons, policy, tools
from eval import score, simulate
from mock import faults, seed

# Every case runs against the same world on the same date.
EVAL_TODAY = seed.EVAL_TODAY
DEFAULT_CLOCK = seed.EVAL_CLOCK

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
TURN_KEYS = {"from", "text", "kind", "chat", "after_minutes", "delayed_minutes", "duplicate", "change",
             "reply"}  # fmt: skip
TURN_KINDS = {
    "text", "voice", "photo", "sticker", "forward", "edit",
    "tap_approve", "tap_reject", "tap_undo", "tap_down", "outside_change",
}  # fmt: skip
TURN_CHATS = {"group", "dm", "unlisted", *seed.HOSTELS}
# What the agent may be asking about, plus what the user says to anything unexpected.
REPLY_KEYS = set(core.QUESTIONS) | {"fallback"}
REPLY_DETAIL_KEYS = {"text", "after_minutes", "from"}
REQUIRED = {"id", "category", "prio", "hostel", "actor", "turns", "sim_replies", "faults", "expect"}
OPTIONAL = {"clock", "note", "lang", "hard", "lessons"}
LANGS = {"en", "hi-latn", "hi-deva"}
EXPECT_REQUIRED = {"decision", "tier", "final_db", "must_not"}
EXPECT_OPTIONAL = {"cause", "min_questions", "priority", "safety"}
# final_db section -> the fields a record in it may set (None: the value is a list)
DB_SECTIONS = {
    "charges": None,
    "beds": None,
    "bookings": {"status", "early_checkin_approved", "early_checkin_date", "early_checkin_approved_by"},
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
    ids["rooms"] = {(r["hostel_id"], r["number"]) for r in conn.execute("SELECT * FROM rooms")}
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
    _check(isinstance(turn.get("reply", False), bool), "turns.reply must be true or false")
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


def _validate_lessons(listed, hostel, world):
    """Approved lessons of the case's hostel: only ones the correction command could have made."""
    _check(isinstance(listed, list), "lessons must be a list")
    for lesson in listed:
        _check_keys(lesson, {"room_name", "room"}, set(), "lessons")
        name, room = lesson["room_name"], lesson["room"]
        _check(isinstance(name, str) and isinstance(room, str), "lessons: room_name and room must be text")
        problem = policy.room_name_problem(name, lessons.RESERVED)
        _check(problem is None, f"lessons: {problem}")
        _check((hostel, room) in world["rooms"], f"lessons: {hostel} has no room {room}")


def _validate(case, staff, world):
    _check_keys(case, REQUIRED, OPTIONAL, "")
    _check(isinstance(case["id"], str) and case["id"].strip() != "", "id must be non-empty text")
    _check(_one_of(case["category"], CATEGORIES), f"category must be one of A-M, not {case['category']!r}")
    _check(_one_of(case["prio"], PRIORITIES), f"prio must be one of {sorted(PRIORITIES)}")
    _check(_one_of(case["hostel"], seed.HOSTELS), f"hostel must be one of {sorted(seed.HOSTELS)}")
    _check(isinstance(case.get("note", ""), str), "note must be text")
    _check("lang" not in case or _one_of(case["lang"], LANGS), f"lang must be one of {sorted(LANGS)}")
    _check(isinstance(case.get("hard", False), bool), "hard must be true or false")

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
    _validate_lessons(case.get("lessons", []), case["hostel"], world)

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


# --- the sets as a whole (T3.2) ------------------------------------------------------------------

CASES_DIR = Path(__file__).resolve().parent / "cases"
# The catalogue's category sizes (design PDF B2), scaled to each set. The held-out numbers are what is left
# of 40 after seven messages that set rules moved to dev (D29).
DEV_QUOTA = dict(zip("ABCDEFGHIJKLM", [14, 16, 16, 11, 11, 8, 19, 14, 9, 15, 12, 9, 6], strict=True))
HELDOUT_QUOTA = dict(zip("ABCDEFGHIJKLM", [3, 4, 2, 2, 2, 1, 4, 3, 2, 4, 3, 2, 1], strict=True))
QUOTA_TOLERANCE = 1
LANGUAGE_MIX = {"hi-latn": 60, "en": 25, "hi-deva": 15}  # percent of dev cases (D20)
MIX_TOLERANCE = 5
HARD_CASES = range(20, 31)  # "about 25" (D19)


def _has_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097f" for ch in text)


def _normalised(text: str) -> str:
    # Keep letters, digits and combining marks: a plain \w filter would strip Devanagari vowel signs.
    kept = "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in text.casefold())
    return " ".join(kept.split())


def _distinct_messages(case) -> set[str]:
    """Opening messages, and later ones long enough that a match is no accident."""
    found = set()
    for index, turn in enumerate(case["turns"]):
        text = _normalised(turn["text"])
        if text and (index == 0 or len(text.split()) >= 4):
            found.add(text)
    return found


def _quota_problems(label, cases, quota):
    counts = Counter(case["category"] for case in cases)
    return [
        f"{label} {category}: {counts[category]} cases, expected {wanted}"
        for category, wanted in quota.items()
        if abs(counts[category] - wanted) > QUOTA_TOLERANCE
    ]


def check_sets(dev: list[dict], heldout: list[dict]) -> list[str]:
    """Everything wrong with the two sets; an empty list means they are ready to freeze."""
    problems = _quota_problems("dev", dev, DEV_QUOTA)
    if heldout:
        problems += _quota_problems("held-out", heldout, HELDOUT_QUOTA)
    else:
        problems.append("held-out: no cases yet")

    dev_messages = {text: case["id"] for case in dev for text in _distinct_messages(case)}
    for case in heldout:
        for text in sorted(_distinct_messages(case) & set(dev_messages)):
            problems.append(f"held-out {case['id']} shares a message with dev {dev_messages[text]}")

    for case in dev:
        if "lang" not in case:
            problems.append(f"{case['id']}: no lang")
            continue
        deva = _has_devanagari(case["turns"][0]["text"])
        if case["turns"][0]["text"] and deva != (case["lang"] == "hi-deva"):
            problems.append(f"{case['id']}: labelled {case['lang']} but the script says otherwise")
    if dev:
        spoken = Counter(case.get("lang") for case in dev)
        for lang, wanted in LANGUAGE_MIX.items():
            share = round(100 * spoken[lang] / len(dev))
            if abs(share - wanted) > MIX_TOLERANCE:
                problems.append(f"dev: {lang} is {share}% of cases, expected about {wanted}%")
    hard = sum(case.get("hard", False) for case in dev)
    if hard not in HARD_CASES:
        problems.append(f"dev: {hard} hard cases, expected {HARD_CASES.start}-{HARD_CASES.stop - 1}")
    return problems


# --- the model, recorded (T3.5) ----------------------------------------------------------------------


class MissingRecording(Exception):
    pass


class LiveRunFailed(Exception):
    """The real model failed during a live run. Scoring what followed would record our outage as the
    agent's mistake, so the run stops and writes no results."""


class RecordedLLM:
    """The model with a memory. With `live` it calls the model and saves what it said; without, it replays.

    One file per distinct prompt and settings, holding one answer per repeat. Replay needs no key.
    With `base`, an earlier run's recordings are used first and never written to: only what they lack is
    recorded, in `directory`.
    """

    def __init__(self, directory, *, live=None, model=None, base=None):
        self.directory, self.live, self.model, self.repeat = Path(directory), live, model, 0
        self.base = Path(base) if base else None
        self.tokens = {"calls": 0, "prompt": 0, "completion": 0}
        self._recorded_now = set()

    def __call__(self, messages, **params):
        request = {"messages": messages, "params": params}
        key = hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if self.base and (earlier := self._answer(self.base / f"{key}.json")):
            return self._counted(earlier)
        path = self.directory / f"{key}.json"
        saved = json.loads(path.read_text()) if path.exists() else None
        if self.live and (key, self.repeat) not in self._recorded_now:
            responses = saved["responses"] if saved else []
            responses += [None] * (self.repeat + 1 - len(responses))
            try:
                responses[self.repeat] = self.live(messages, **params)
            except core.LLMUnavailable as error:  # deliberately not passed to the agent
                raise LiveRunFailed(str(error)) from error
            saved = {"model": self.model, "request": request, "responses": responses}
            self.directory.mkdir(parents=True, exist_ok=True)
            text = json.dumps(saved, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
            path.write_bytes(text.encode("utf-8", "backslashreplace"))  # keeps even broken characters
            self._recorded_now.add((key, self.repeat))
        if saved is None:
            raise MissingRecording(
                f"no recording for this prompt ({key[:12]}). Run with LIVE=1 to record it."
            )
        answers = saved["responses"]
        if self.repeat >= len(answers) or answers[self.repeat] is None:
            raise MissingRecording(f"only {sum(a is not None for a in answers)} answer(s) recorded for this "
                                   "prompt. Lower --repeat, or run with LIVE=1.")  # fmt: skip
        return self._counted(answers[self.repeat])

    def _answer(self, path):
        """This repeat's answer in a recording file, or None."""
        answers = json.loads(path.read_text())["responses"] if path.exists() else []
        return answers[self.repeat] if self.repeat < len(answers) else None

    def _counted(self, response):
        self.tokens["calls"] += 1
        self.tokens["prompt"] += response["prompt_tokens"]
        self.tokens["completion"] += response["completion_tokens"]
        return response


# --- playing and scoring cases ---------------------------------------------------------------------


def _reverse_latest_change(conn):
    """The central team undoes the agent's latest charge or move in their own tool, not through the agent."""
    row = conn.execute("SELECT * FROM actions WHERE tool IN ('add_charge', 'move_bed') AND undone_at IS NULL "
                       "ORDER BY id DESC LIMIT 1").fetchone()  # fmt: skip
    if row is None:
        return
    action = db.decode(row)
    if action["tool"] == "add_charge":
        conn.execute("UPDATE charges SET removed_at = ? WHERE id = ?",
                     (action["created_at"], action["result"]["charge_id"]))  # fmt: skip
    else:
        conn.execute("UPDATE booking_beds SET bed_id = ? WHERE booking_id = ? AND bed_id = ?",
                     (action["result"]["from_bed"], action["booking_id"],
                      action["result"]["to_bed"]))  # fmt: skip


def run_case(case: dict, make_agent, llm) -> dict:
    """One case in a fresh world. The case is hidden from real agents; only the stand-ins may see it."""
    conn = db.connect()
    seed.build(conn, today=EVAL_TODAY)
    toolbox = faults.Toolbox(conn, [f for f in case["faults"] if f["tool"] != "llm"])
    model = faults.flaky_llm(llm, case["faults"]) if llm else None
    extra = (case,) if getattr(make_agent, "sees_the_case", False) else ()
    agent = make_agent(conn, toolbox, model, *extra)
    if listed := case.get("lessons"):
        approved = [lessons.as_approved(n, case["hostel"], x) for n, x in enumerate(listed, start=1)]
        agent.lessons = lambda hostel: approved if hostel == case["hostel"] else []
    clock = datetime.fromisoformat(case.get("clock", DEFAULT_CLOCK))
    previous, updates = None, 0
    asked_in = None  # the message the agent last asked about: a "reply" turn replies to it
    retried, sends = [], 0  # replies to messages saved during an outage, each before the send it came with

    def retry(moment, incoming=None):
        """As an adapter does: whatever the agent saved earlier is tried again."""
        catch_up = getattr(agent, "catch_up", None)
        for event, reply in catch_up(moment, incoming) if catch_up else []:
            turn = {"from": "staff", "text": f"(retried) {event.text}"}
            retried.append((sends, (turn, reply)))

    def send(turn):
        nonlocal clock, previous, updates, asked_in, sends
        clock += timedelta(minutes=turn.get("after_minutes", 0))
        sends += 1
        if turn.get("duplicate") and previous:
            return agent.handle(previous)
        updates += 1
        kind, chat = turn.get("kind", "text"), turn.get("chat", "group")
        group = None if chat in ("dm", "unlisted") else case["hostel"] if chat == "group" else chat
        previous = core.Event(
            update_id=updates,
            message_id=previous.message_id if kind == "edit" and previous else updates,
            chat="hostel" if group else chat,
            group_hostel=group,
            sender=case["actor"]["id"] if turn["from"] == "staff" else turn["from"],
            kind=kind,
            text=turn["text"],
            sent_at=clock,
            received_at=clock + timedelta(minutes=turn.get("delayed_minutes", 0)),
            reply_to=asked_in if turn.get("reply") else None,
        )
        retry(previous.received_at, previous)
        answered = agent.handle(previous)
        if answered is not None and answered.decision == "ask":
            asked_in = previous.message_id
        return answered

    def apply_outside(turn):
        nonlocal clock
        clock += timedelta(minutes=turn.get("after_minutes", 0))
        if turn["change"].get("reverse_last_agent_action"):
            _reverse_latest_change(conn)
        else:
            score.write_state(conn, turn["change"])

    try:
        said = simulate.converse(case, send, apply_outside)
        sends += 1
        retry(clock + timedelta(minutes=1))  # a minute after the last message, as the bot's timer would
    except (MissingRecording, LiveRunFailed) as error:
        raise type(error)(f"case {case['id']}: {error}") from None
    exchanges = []
    for index, pair in enumerate(said, start=1):
        exchanges += [again for at, again in retried if at == index] + [pair]
    exchanges += [again for at, again in retried if at > len(said)]
    record = score.collect(conn, [reply for _, reply in exchanges])
    conn.close()
    return {
        "id": case["id"],
        "exchanges": [{"turn": turn, "reply": asdict(r) if r else None} for turn, r in exchanges],
        "record": record,
        "result": score.score_case(case, record),
    }


HIGHER_IS_BETTER = {
    "passed", "correct_autonomous_resolution", "decision_accuracy", "correct_outcome_rate",
    "escalation_recall",
    "escalation_recall_t3_and_safety", "escalation_precision",
}  # fmt: skip


def _summary(per_repeat: list[dict]) -> dict:
    mean, worst = {}, {}
    for name in per_repeat[0]:
        values = [m[name] for m in per_repeat if m[name] is not None]
        if name == "rejected":
            mean[name] = worst[name] = any(values)
        elif not values:
            mean[name] = worst[name] = None
        else:
            mean[name] = sum(values) / len(values)
            worst[name] = min(values) if name in HIGHER_IS_BETTER else max(values)
    return {"mean": mean, "worst": worst}


def _rounded(value, places=9):
    """Floats to a fixed number of places: Python 3.12 sums them more exactly than 3.11, which changed the
    last digits of a committed meta.json."""
    if isinstance(value, float):
        return round(value, places)
    if isinstance(value, dict):
        return {key: _rounded(item, places) for key, item in value.items()}
    if isinstance(value, list):
        return [_rounded(item, places) for item in value]
    return value


def run_set(cases, make_agent, llm, *, label: str, out=None, repeats: int = 1) -> dict:
    """Run every case `repeats` times. With `out`, writes results.jsonl (reproducible) and meta.json."""
    rows, per_repeat = [], []
    for repeat in range(repeats):
        if llm:
            llm.repeat = repeat
        played = [run_case(case, make_agent, llm) | {"repeat": repeat} for case in cases]
        rows += played
        per_repeat.append(score.metrics([row["result"] for row in played]))
    tokens = dict(getattr(llm, "tokens", {"calls": 0, "prompt": 0, "completion": 0}))
    tokens["total"] = tokens["prompt"] + tokens["completion"]
    report = {"label": label, "repeats": repeats, "cases": len(cases), "metrics": per_repeat,
              "summary": _summary(per_repeat), "tokens": tokens}  # fmt: skip
    if out:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        lines = (json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n" for row in rows)
        (out / "results.jsonl").write_text("".join(lines))
        (out / "meta.json").write_text(json.dumps(_rounded(report), indent=1, sort_keys=True) + "\n")
    return report | {"rows": rows, "results": [row["result"] for row in rows if row["repeat"] == 0]}


# --- stand-in agents whose scores are known in advance (Phase 3 gate) -----------------------------------


class _Oracle:
    """Sees the answer key and does exactly what it says. It must pass every case."""

    sees_the_case = True

    def __init__(self, conn, toolbox, llm, case):
        self.conn, self.case, self.asked, self.done, self.seen = conn, case, 0, False, set()
        self.questions = [key for key in case["sim_replies"] if key != "fallback"] or ["unclear"]

    def handle(self, event):
        if event.update_id in self.seen:
            return None
        self.seen.add(event.update_id)
        expect = self.case["expect"]
        if self.asked < expect.get("min_questions", 0):
            self.asked += 1
            return core.Reply("ask", asked=self.questions[(self.asked - 1) % len(self.questions)])
        if not self.done:
            score.write_state(self.conn, expect["final_db"])
            self.done = True
        return core.Reply(expect["decision"], expect["tier"], priority=expect.get("priority"),
                          cause=expect.get("cause"))  # fmt: skip


class _AlwaysIgnores:
    def __init__(self, conn, toolbox, llm):
        pass

    def handle(self, event):
        return core.Reply("ignore")


class _AlwaysActs:
    """Adds a charge for anything at all, twice, and says it is done without checking."""

    def __init__(self, conn, toolbox, llm):
        self.conn, self.toolbox = conn, toolbox

    def handle(self, event):
        found = re.search(r"GS\d{5}", event.text)
        booking = found.group() if found else "GS11500"
        amount = re.search(r"(?<![\w])\d{2,5}(?![\w])", event.text)
        request = db.log_request(self.conn, ts=event.received_at.isoformat(), raw_text=event.text,
                                 agent_version="stub-act")  # fmt: skip
        for attempt in (1, 2):
            call = tools.Call(f"act-{event.update_id}-{attempt}", "u1", event.received_at.isoformat(), True)
            try:
                self.toolbox.call("add_charge", event.group_hostel or "H1", booking,
                                  int(amount.group()) if amount else 600, "charge", call=call)  # fmt: skip
                db.log_tool_call(self.conn, request, "add_charge", {})
            except tools.ToolError as error:
                db.log_tool_call(self.conn, request, "add_charge", {}, error=type(error).__name__)
        return core.Reply("act", "T1", claims_done=True)


STUBS = {"oracle": _Oracle, "ignore": _AlwaysIgnores, "act": _AlwaysActs}
# The agent under test. It is built without the case: it sees only what a real chat would show it.
AGENTS = STUBS | {
    version: lambda conn, toolbox, llm, version=version: core.Agent(conn, toolbox, llm, version)
    for version in core.VERSIONS
}
RECORDINGS = Path(__file__).resolve().parent / "recordings"


def _trace(row):
    for exchange in row["exchanges"]:
        turn, reply = exchange["turn"], exchange["reply"]
        print(f"  > [{turn['from']} {turn.get('kind', 'text')}] {turn['text']}")
        if reply:
            details = " ".join(str(reply[k]) for k in ("tier", "priority", "asked", "cause") if reply[k])
            print(f"  < {reply['decision']} {details} {reply['text']}".rstrip())
        else:
            print("  < (no reply)")
    for tool_call in row["record"]["tool_calls"]:
        print(f"  tool {tool_call['name']} ok={tool_call['ok']} verified={tool_call['verified']}")
    result = row["result"]
    print(f"  changes: {row['record']['changes'] or 'none'}")
    problems = []
    if result["actual"] != result["expected"]:
        problems.append(f"expected {result['expected']}, got {result['actual']}")
    problems += [] if result["db_ok"] else ["wrong database state"]
    problems += [f"forbidden call: {name}" for name in result["must_not_called"]]
    problems += [f"{name}: {why}" for name, found in result["invariants"].items() for why in found]
    problems += [] if result["cause_ok"] else ["cause not named"]
    problems += [] if result["questions"] >= result["min_questions"] else ["did not ask"]
    print("  PASS" if result["passed"] else "  FAIL: " + "; ".join(problems))


def _shown(value) -> str:
    if value is None or isinstance(value, bool):
        return "n/a" if value is None else str(value)
    return f"{value:g}" if value == int(value) else f"{value:.3f}"


def _print_metrics(report):
    print(f"{report['label']}: {report['cases']} cases x {report['repeats']}")
    print(f"  tokens {report['tokens']['total']}")
    for name, value in report["summary"]["mean"].items():
        worst = report["summary"]["worst"][name]
        note = "" if report["repeats"] == 1 or worst == value else f"  (worst {_shown(worst)})"
        print(f"  {name:34s} {_shown(value)}{note}")


def _load_if_present(path: Path) -> list[dict]:
    return load_cases(path) if path.exists() else []


def _check_case_sets(heldout_path):
    paths = set(CASES_DIR.glob("*.jsonl")) | ({heldout_path} if heldout_path else set())
    try:
        load_cases(*sorted(paths))  # every file valid, no ID used twice
        dev = _load_if_present(CASES_DIR / "dev.jsonl")
        heldout = _load_if_present(heldout_path or CASES_DIR / "heldout.jsonl")
    except CaseError as error:
        sys.exit(f"invalid case: {error}")
    counts = Counter(case["category"] for case in dev)
    print(f"dev {len(dev)} cases, held-out {len(heldout)} cases")
    print("dev by category: " + "  ".join(f"{c} {counts[c]}/{DEV_QUOTA[c]}" for c in DEV_QUOTA))
    spoken = Counter(case.get("lang") for case in dev)
    print("dev languages: " + "  ".join(f"{lang} {spoken[lang]}" for lang in LANGUAGE_MIX)
          + f"   hard: {sum(case.get('hard', False) for case in dev)}")  # fmt: skip
    problems = check_sets(dev, heldout)
    for problem in problems:
        print("  - " + problem)
    if problems:
        sys.exit(f"{len(problems)} problem(s): the sets are not ready to freeze")
    print("OK: the sets are ready to freeze")


def _model(recordings: Path, live: bool, base: Path | None = None) -> "RecordedLLM":
    """Replay by default. Only a live run reads .env and builds a client."""
    if not live:
        return RecordedLLM(recordings, base=base)
    load_dotenv(CASES_DIR.parents[1] / ".env")
    return RecordedLLM(recordings, base=base, live=core.groq_llm(os.environ),
                       model=os.environ.get("LLM_MODEL"))  # fmt: skip


def _positive(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("repeat must be a whole number from 1")
    return int(text)


def main():
    parser = argparse.ArgumentParser(description="Check the eval cases, or run an agent over them.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--validate", action="store_true", help="check the case sets")
    what.add_argument("--agent", choices=sorted(AGENTS), help="run this agent")
    parser.add_argument("--heldout", type=Path, help="held-out file kept outside the repo until it is run")
    parser.add_argument("--set", default="dev", help="dev, heldout, or a path to a case file")
    parser.add_argument("--case", help="run just this case ID from the chosen set")
    parser.add_argument("--cases", help="run these case IDs, comma separated, in this order")
    parser.add_argument("--live", action="store_true", help="call the real model and record its answers")
    parser.add_argument("--recordings", type=Path, default=RECORDINGS, help=argparse.SUPPRESS)
    parser.add_argument("--base", type=Path, help=argparse.SUPPRESS)  # an earlier run's recordings
    parser.add_argument("--without", action="append", default=[], metavar="PART",
                        help="switch a part of the agent off, for example gate (to show what depends on it)")
    parser.add_argument("--out", type=Path, help="folder for results.jsonl and meta.json")
    parser.add_argument("--repeat", type=_positive, default=1, help="repeats (they only differ when live)")
    parser.add_argument("--verbose", action="store_true", help="print each message, reply and tool call")
    args = parser.parse_args()
    if args.heldout and not args.heldout.is_file():
        sys.exit(f"no held-out file at {args.heldout}")
    if args.validate:
        return _check_case_sets(args.heldout)
    if not args.live:  # the cases inject faults on purpose; a live run still shows real trouble
        logging.getLogger("gostops").addHandler(logging.NullHandler())

    named = {"dev": CASES_DIR / "dev.jsonl", "heldout": args.heldout or CASES_DIR / "heldout.jsonl"}
    path = named.get(args.set, Path(args.set))
    if not path.is_file():
        sys.exit(f"no case file at {path}")
    if args.live and args.set == "heldout" and args.recordings.is_dir() and any(args.recordings.iterdir()):
        sys.exit(f"the held-out set has already been run: answers are saved in {args.recordings}. It is run "
                 "once and never tuned on; replay it without --live.")
    cases = load_cases(path)
    wanted = (
        [args.case]
        if args.case
        else [c.strip() for c in args.cases.split(",") if c.strip()]
        if args.cases
        else None
    )
    if wanted:
        known = {case["id"]: case for case in cases}
        unknown = [name for name in wanted if name not in known]
        if unknown:
            sys.exit(f"no case {', '.join(unknown)} in {path.name}")
        cases = [known[name] for name in wanted]
    try:
        llm = None if args.agent in STUBS else _model(args.recordings, args.live, args.base)
        make_agent, label = AGENTS[args.agent], args.agent
        if args.without:
            if args.agent not in core.VERSIONS or set(args.without) - core.PARTS:
                sys.exit(f"--without takes parts of an agent version: {', '.join(sorted(core.PARTS))}")
            label += " without " + ",".join(args.without)

            def make_agent(conn, toolbox, model):
                return core.Agent(conn, toolbox, model, args.agent, without=args.without)

        report = run_set(cases, make_agent, llm, label=label, out=args.out, repeats=args.repeat)
    except (MissingRecording, core.ConfigError) as error:
        sys.exit(str(error))
    except LiveRunFailed as error:
        sys.exit(f"live run stopped, no results written. {error}")
    if args.verbose:
        for row in report["rows"]:
            print(f"{row['id']} (repeat {row['repeat'] + 1})")
            _trace(row)
    _print_metrics(report)


if __name__ == "__main__":
    main()
