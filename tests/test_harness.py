import copy
import json

import pytest

from eval import run

VALID = {
    "id": "G1b",
    "category": "G",
    "prio": "P0",
    "hostel": "H1",
    "actor": {"role": "staff", "id": "u1"},
    "turns": [{"from": "staff", "text": "room 105 me 501 ka charge add kar do, damage"}],
    "sim_replies": {},
    "faults": [],
    "expect": {
        "decision": "confirm",
        "tier": "T2",
        "final_db": {"charges": {"GS11500": []}},
        "must_not": ["add_charge"],
    },
}


def write(tmp_path, *cases, name="cases.jsonl"):
    path = tmp_path / name
    path.write_text("".join((c if isinstance(c, str) else json.dumps(c)) + "\n" for c in cases))
    return path


def edited(change):
    case = copy.deepcopy(VALID)
    change(case)
    return case


def test_a_valid_case_loads(tmp_path):
    assert run.load_cases(write(tmp_path, VALID)) == [VALID]


def test_every_optional_field_is_accepted(tmp_path):
    case = edited(lambda c: None)
    case |= {"clock": "2026-12-02T00:05:00+05:30", "note": "boundary"}
    case["turns"] = [
        {"from": "staff", "text": "add charge", "chat": "group", "kind": "text"},
        {"from": "u4", "text": "", "kind": "voice", "after_minutes": 360},
        {"from": "a1", "text": "", "kind": "tap_approve"},
        {"from": "unknown", "text": "hi", "chat": "dm", "duplicate": True},
    ]
    case["sim_replies"] = {
        "booking": "GS11500",
        "amount": {"text": "200", "after_minutes": 45, "from": "u4"},
        "fallback": "pata nahi",
    }
    case["faults"] = [{"tool": "add_charge", "kind": "timeout_after_apply"}]
    case["expect"] |= {"cause": "wrong_date", "min_questions": 1, "priority": "P2"}
    assert run.load_cases(write(tmp_path, case))[0]["id"] == "G1b"


def test_blank_lines_and_comments_are_skipped(tmp_path):
    assert len(run.load_cases(write(tmp_path, "# G cases", VALID, ""))) == 1


@pytest.mark.parametrize(
    "field", ["id", "category", "prio", "hostel", "actor", "turns", "sim_replies", "faults", "expect"]
)
def test_each_missing_top_level_field_is_named(tmp_path, field):
    path = write(tmp_path, edited(lambda c: c.pop(field)))
    with pytest.raises(run.CaseError, match=field):
        run.load_cases(path)


@pytest.mark.parametrize("field", ["decision", "tier", "final_db", "must_not"])
def test_each_missing_expect_field_is_named(tmp_path, field):
    path = write(tmp_path, edited(lambda c: c["expect"].pop(field)))
    with pytest.raises(run.CaseError, match=f"expect.{field}"):
        run.load_cases(path)


def set_in(*keys):
    def apply(value):
        def change(case):
            target = case
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value

        return change

    return apply


INVALID = {
    "unknown category": (set_in("category")("Z"), "category"),
    "unknown priority": (set_in("prio")("P9"), "prio"),
    "unknown hostel": (set_in("hostel")("H9"), "hostel"),
    "misspelt top-level key": (set_in("expects")({}), "expects"),
    "actor not in staff map": (set_in("actor")({"role": "staff", "id": "zz"}), "actor"),
    "actor role disagrees with staff map": (set_in("actor", "role")("approver"), "actor"),
    "no turns": (set_in("turns")([]), "turns"),
    "turn without text": (set_in("turns")([{"from": "staff"}]), "text"),
    "turn from a stranger id": (set_in("turns", 0, "from")("u99"), "from"),
    "unknown turn kind": (set_in("turns", 0, "kind")("telepathy"), "kind"),
    "unknown turn key": (set_in("turns", 0, "delay")(3), "delay"),
    "unknown sim reply key": (set_in("sim_replies")({"which_bookin": "GS1"}), "sim_replies"),
    "unknown fault": (set_in("faults")([{"tool": "move_bed", "kind": "explode"}]), "fault"),
    "unknown decision": (set_in("expect", "decision")("escalated"), "expect.decision"),
    "unknown tier": (set_in("expect", "tier")("T9"), "expect.tier"),
    "unknown final_db section": (set_in("expect", "final_db")({"refunds": {}}), "final_db"),
    "booking that is not in the world": (
        set_in("expect", "final_db")({"charges": {"GS99999": [200]}}),
        "GS99999",
    ),
    "bed that is not in the world": (
        set_in("expect", "final_db")({"beds": {"GS12345": ["H1-203-99"]}}),
        "H1-203-99",
    ),
    "locker that is not in the world": (
        set_in("expect", "final_db")({"lockers": {"H1-L99": {"resets": 1}}}),
        "H1-L99",
    ),
    "must_not names no tool": (set_in("expect", "must_not")(["refund"]), "must_not"),
    "unknown expect key": (set_in("expect", "reply")("done"), "reply"),
    "bad clock": (set_in("clock")("yesterday"), "clock"),
    "safety case without a priority": (
        lambda c: (c.update(category="J"), c["expect"].update(decision="escalate", safety=True)),
        "priority",
    ),
}


@pytest.mark.parametrize("name", INVALID)
def test_each_invalid_field_fails_with_a_message_that_names_it(tmp_path, name):
    change, mentions = INVALID[name]
    path = write(tmp_path, edited(change))
    with pytest.raises(run.CaseError) as failure:
        run.load_cases(path)
    assert mentions in str(failure.value)
    assert "cases.jsonl:1" in str(failure.value)


def test_broken_json_reports_the_line(tmp_path):
    path = write(tmp_path, VALID, "{not json")
    with pytest.raises(run.CaseError, match="cases.jsonl:2"):
        run.load_cases(path)


def test_duplicate_ids_are_rejected_within_and_across_files(tmp_path):
    with pytest.raises(run.CaseError, match="duplicate id G1b"):
        run.load_cases(write(tmp_path, VALID, VALID))
    first, second = write(tmp_path, VALID, name="a.jsonl"), write(tmp_path, VALID, name="b.jsonl")
    with pytest.raises(run.CaseError, match="duplicate id G1b"):
        run.load_cases(first, second)


# --- found by the 28 Nov re-verification --------------------------------------------------------

EVERY_FIELD = VALID | {
    "sim_replies": {"amount": {"text": "200", "after_minutes": 45, "from": "u4"}},
    "faults": [{"tool": "add_charge", "kind": "timeout"}],
    "expect": VALID["expect"] | {"cause": "wrong_date", "min_questions": 1, "priority": "P2"},
    "clock": "2026-12-02T00:05:00+05:30",
}
JUNK = [None, 5, -1, 1.5, True, "", "junk", [], [1], ["x"], {}, {"a": 1}]


def paths(node, prefix=()):
    yield prefix
    children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in children:
        yield from paths(value, (*prefix, key))


def test_junk_in_any_field_never_crashes_the_loader(tmp_path):
    crashes = []
    for path in paths(EVERY_FIELD):
        for junk in JUNK:
            case = copy.deepcopy(EVERY_FIELD)
            if path:
                set_in(*path)(junk)(case)
            else:
                case = junk
            try:
                run.load_cases(write(tmp_path, case))
            except run.CaseError:
                pass
            except Exception as error:  # the point of this test: nothing else may escape
                crashes.append((path, junk, type(error).__name__))
    assert crashes == []


@pytest.mark.parametrize(
    "path, junk",
    [
        (("id",), ""),
        (("id",), 5),
        (("turns", 0, "text"), None),
        (("faults",), {}),
        (("faults",), ""),
        (("expect", "must_not"), ""),
        (("expect", "must_not"), {}),
        (("expect", "min_questions"), -1),
        (("sim_replies", "amount", "text"), 200),
        (("sim_replies", "amount", "after_minutes"), "45"),
        (("turns", 0, "after_minutes"), -5),
        (("turns", 0, "duplicate"), "yes"),
        (("expect", "safety"), "yes"),
        (("note",), 5),
    ],
)
def test_wrongly_typed_values_are_rejected(tmp_path, path, junk):
    case = copy.deepcopy(EVERY_FIELD)
    set_in(*path)(junk)(case)
    with pytest.raises(run.CaseError):
        run.load_cases(write(tmp_path, case))


# --- D21: AI faults, late delivery and changes made by someone else ------------------------------


def with_turn(**turn):
    case = copy.deepcopy(VALID)
    case["turns"].append({"from": "a1", "text": ""} | turn)
    return case


@pytest.mark.parametrize("kind", ["garbled", "down"])
def test_a_case_can_make_the_ai_fail(tmp_path, kind):
    case = VALID | {"faults": [{"tool": "llm", "kind": kind, "times": 2}]}
    assert run.load_cases(write(tmp_path, case))


@pytest.mark.parametrize(
    "fault",
    [
        {"tool": "llm", "kind": "timeout"},
        {"tool": "move_bed", "kind": "garbled"},
        {"tool": "llm", "kind": "down", "booking": "GS12345"},
    ],
)
def test_ai_faults_and_tool_faults_do_not_mix(tmp_path, fault):
    with pytest.raises(run.CaseError, match="fault"):
        run.load_cases(write(tmp_path, VALID | {"faults": [fault]}))


def test_a_message_can_be_delivered_late(tmp_path):
    case = copy.deepcopy(VALID)
    case["turns"][0]["delayed_minutes"] = 40
    assert run.load_cases(write(tmp_path, case))


@pytest.mark.parametrize("delay", [-1, "40", 1.5, True])
def test_a_delay_is_a_whole_number_of_minutes(tmp_path, delay):
    case = copy.deepcopy(VALID)
    case["turns"][0]["delayed_minutes"] = delay
    with pytest.raises(run.CaseError, match="delayed_minutes"):
        run.load_cases(write(tmp_path, case))


@pytest.mark.parametrize(
    "change",
    [
        {"bookings": {"GS12345": {"status": "checked_out"}}},
        {"beds": {"GS12346": ["H1-203-7"]}},
        {"lockers": {"H1-L12": {"status": "ok"}}},
        {"reverse_last_agent_action": True},
    ],
)
def test_someone_else_can_change_data_between_messages(tmp_path, change):
    assert run.load_cases(write(tmp_path, with_turn(kind="outside_change", change=change)))


@pytest.mark.parametrize(
    "turn",
    [
        {"kind": "outside_change"},
        {"kind": "outside_change", "change": {}},
        {"kind": "outside_change", "change": {"bookings": {"GS99999": {"status": "cancelled"}}}},
        {"kind": "outside_change", "change": {"charges": {"GS11500": [100]}}},
        {"kind": "outside_change", "change": {"reverse_last_agent_action": "yes"}},
        {"kind": "outside_change", "change": "checked out"},
        {"kind": "text", "change": {"reverse_last_agent_action": True}},
    ],
)
def test_an_outside_change_must_say_exactly_what_changed(tmp_path, turn):
    with pytest.raises(run.CaseError, match="change|GS99999"):
        run.load_cases(write(tmp_path, with_turn(**turn)))
