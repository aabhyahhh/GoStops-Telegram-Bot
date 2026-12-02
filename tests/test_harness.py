import copy
import json
import subprocess
import sys

import pytest

from agent import tools
from eval import report, run
from mock import faults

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


# --- T3.2: checks over the whole case sets --------------------------------------------------------


def case_in(category, number, text, **extra):
    case = copy.deepcopy(VALID)
    case |= {"id": f"{category}{number}", "category": category} | extra
    case["turns"] = [{"from": "staff", "text": text}]
    return case


def full_set(quota, prefix, *, hard=0):
    """A set that meets the quota: unique text, the agreed language mix, `hard` hard cases."""
    cases = []
    for category, count in quota.items():
        cases += [case_in(category, f"{prefix}{n}", f"{prefix} message {category} {n}") for n in range(count)]
    for index, case in enumerate(cases):
        share = index % 20
        case["lang"] = "hi-latn" if share < 12 else "en" if share < 17 else "hi-deva"
        if case["lang"] == "hi-deva":
            case["turns"][0]["text"] += " गेस्ट"
        if index < hard:
            case["hard"] = True
    return cases


def good_sets():
    return full_set(run.DEV_QUOTA, "d", hard=25), full_set(run.HELDOUT_QUOTA, "h")


def test_the_quotas_are_the_catalogue_split():
    # held-out: 40 minus the seven moved to dev when they set rules (D29)
    assert sum(run.DEV_QUOTA.values()) == 160 and sum(run.HELDOUT_QUOTA.values()) == 33
    assert set(run.DEV_QUOTA) == set(run.HELDOUT_QUOTA) == run.CATEGORIES


def test_complete_sets_have_no_problems():
    assert run.check_sets(*good_sets()) == []


def test_a_short_category_is_named_with_both_numbers():
    dev, heldout = good_sets()
    dev = [c for c in dev if c["category"] != "G"] + [c for c in dev if c["category"] == "G"][:10]
    assert any("dev G: 10 cases, expected 19" in p for p in run.check_sets(dev, heldout))


def test_a_count_one_off_the_quota_is_within_tolerance():
    dev, heldout = good_sets()
    dev.remove(next(c for c in dev if c["category"] == "G" and not c.get("hard")))
    assert run.check_sets(dev, heldout) == []


@pytest.mark.parametrize(
    "copied",
    [
        "d message A 0",
        "  D MESSAGE a 0!! ",
        "d, message... A   0?",
    ],
)
def test_a_dev_message_copied_into_heldout_is_caught_however_it_is_punctuated(copied):
    dev, heldout = good_sets()
    heldout[0]["turns"][0]["text"] = copied
    assert any("shares a message with dev" in p for p in run.check_sets(dev, heldout))


def test_a_shared_follow_up_such_as_an_id_alone_is_not_overlap():
    dev, heldout = good_sets()
    for case in (dev[0], heldout[0]):
        case["turns"].append({"from": "staff", "text": "GS12345"})
    assert run.check_sets(dev, heldout) == []


def test_empty_texts_of_button_taps_are_not_overlap():
    dev, heldout = good_sets()
    for case in (dev[0], heldout[0]):
        case["turns"].append({"from": "a1", "text": "", "kind": "tap_approve"})
    assert run.check_sets(dev, heldout) == []


def test_every_dev_case_must_say_its_language():
    dev, heldout = good_sets()
    del dev[3]["lang"]
    assert any("dA3: no lang" in p or "no lang" in p for p in run.check_sets(dev, heldout))


def test_a_devanagari_message_must_be_labelled_devanagari():
    dev, heldout = good_sets()
    dev[0]["turns"][0]["text"] = "गेस्ट का लॉकर"
    assert any("labelled hi-latn" in p for p in run.check_sets(dev, heldout))


def test_the_language_mix_and_hard_share_are_checked():
    dev, heldout = good_sets()
    for case in dev:
        case["lang"] = "en"
        case.pop("hard", None)
    problems = " | ".join(run.check_sets(dev, heldout))
    assert "hi-latn is 0%" in problems and "0 hard cases" in problems


def test_missing_heldout_is_reported_not_ignored():
    dev, _ = good_sets()
    assert any("held-out" in p for p in run.check_sets(dev, []))


@pytest.mark.parametrize("field, value", [("lang", "french"), ("lang", 5), ("hard", "yes")])
def test_lang_and_hard_are_validated(tmp_path, field, value):
    with pytest.raises(run.CaseError, match=field):
        run.load_cases(write(tmp_path, VALID | {field: value}))


# --- T3.2: the plain-words table the owner reviews (D22) -------------------------------------------


def review(**changes):
    case = copy.deepcopy(VALID) | {"lang": "hi-latn", "note": "above the automatic cap"}
    case |= changes
    return report.review_table([case])


def test_review_shows_id_message_outcome_and_reason():
    text = review()
    for expected in [
        "G1b",
        "room 105 me 501 ka charge add kar do, damage",
        "approver",
        "Nothing changes",
        "above the automatic cap",
        "Asha",
    ]:
        assert expected in text, expected


def test_review_describes_each_database_change_in_words():
    expect = VALID["expect"] | {
        "decision": "act", "tier": "T1", "must_not": [],
        "final_db": {"charges": {"GS11500": [200, 300]}, "beds": {"GS12345": ["H1-203-7"]},
                     "lockers": {"H1-L12": {"status": "ok", "resets": 1}}}}  # fmt: skip
    text = review(expect=expect)
    assert "adds Rs 200 and Rs 300 to GS11500" in text
    assert "GS12345 ends on bed H1-203-7" in text
    assert "locker H1-L12: status ok, resets 1" in text


def test_review_shows_later_turns_taps_faults_and_replies():
    turns = VALID["turns"] + [
        {"from": "a1", "text": "", "kind": "tap_approve", "after_minutes": 1440},
        {"from": "a1", "text": "", "kind": "outside_change", "change": {"reverse_last_agent_action": True}},
    ]
    text = review(turns=turns, faults=[{"tool": "llm", "kind": "down"}], sim_replies={"amount": "200"})
    for expected in [
        "taps Approve",
        "24 h later",
        "reverses the agent's last change",
        "AI is down",
        "asked for amount",
    ]:
        assert expected in text, expected


def test_review_warns_that_it_must_not_be_read_before_the_heldout_set_is_frozen():
    assert "held-out" in review().split("##")[0]


def test_review_keeps_pipes_and_newlines_from_breaking_the_table():
    turns = [{"from": "staff", "text": "a | b\nc"}]
    rows = [line for line in review(turns=turns).splitlines() if line.startswith("| G1b")]
    assert len(rows) == 1 and rows[0].count("|") - rows[0].count("\\|") == 4


def test_the_committed_case_files_are_valid():
    paths = sorted(run.CASES_DIR.glob("*.jsonl"))
    assert paths and len(run.load_cases(*paths)) >= 42


def test_review_command_prints_only_the_requested_categories():
    command = [sys.executable, "-m", "eval.report", "review", "H"]
    out = subprocess.run(command, cwd=run.CASES_DIR.parents[1], capture_output=True, text=True, check=True)
    assert "## Category H" in out.stdout and "## Category G" not in out.stdout


def test_review_names_the_only_tool_allowed_rather_than_every_forbidden_one():
    others = sorted(set(tools.WRITES) - {"add_charge"})
    text = review(expect=VALID["expect"] | {"decision": "act", "tier": "T1", "must_not": others})
    assert "Only add_charge may change data" in text and "Must not call:" not in text


@pytest.mark.parametrize("kind", sorted(faults.KINDS))
def test_review_says_every_tool_fault_in_plain_words(kind):
    extra = {"booking": "GS12345"} if kind == "checkout_first" else {}
    tool = "get_booking" if kind == "stale_read" else "add_charge"
    text = review(faults=[{"tool": tool, "kind": kind, "times": 2} | extra])
    setup = next(part for part in text.split("<br>") if "Setup:" in part)
    assert kind not in setup.replace("times out", ""), setup
    assert tool in setup and "(2 times)" in setup


@pytest.mark.parametrize(
    "kind, words", [("forward", "forwards a message"), ("edit", "edits the earlier message")]
)
def test_review_says_what_a_forward_or_an_edit_is(kind, words):
    turns = [{"from": "staff", "text": "abc", "kind": kind}]
    text = review(turns=turns)
    assert words in text and f"[{kind}]" not in text


# --- the held-out file can live outside the repo until the one held-out run ------------------------


def validate(*extra):
    command = [sys.executable, "-m", "eval.run", "--validate", *extra]
    return subprocess.run(command, cwd=run.CASES_DIR.parents[1], capture_output=True, text=True)


def test_validate_reads_a_heldout_file_from_anywhere(tmp_path):
    outside = write(tmp_path, VALID | {"id": "H-X1"}, name="elsewhere.jsonl")
    result = validate("--heldout", str(outside))
    assert "held-out 1 cases" in result.stdout


def test_validate_catches_a_heldout_id_that_dev_already_uses(tmp_path):
    result = validate("--heldout", str(write(tmp_path, VALID | {"id": "G2"}, name="elsewhere.jsonl")))
    assert result.returncode != 0 and "duplicate id G2" in result.stderr


def test_validate_says_so_when_the_named_heldout_file_is_missing(tmp_path):
    result = validate("--heldout", str(tmp_path / "nope.jsonl"))
    assert result.returncode != 0 and "nope.jsonl" in result.stderr


def test_validate_does_not_print_heldout_messages(tmp_path):
    case = copy.deepcopy(VALID) | {"id": "H-X2"}
    case["turns"] = [{"from": "staff", "text": "a very secret held-out sentence about towels"}]
    result = validate("--heldout", str(write(tmp_path, case, name="elsewhere.jsonl")))
    assert "secret held-out sentence" not in result.stdout + result.stderr


def test_a_live_heldout_run_refuses_to_run_a_second_time(tmp_path):
    """The held-out set is run once and never tuned on: answers already recorded mean it has been run."""
    held = write(tmp_path, VALID | {"id": "H-X3"}, name="elsewhere.jsonl")
    recorded = tmp_path / "r4"
    recorded.mkdir()
    (recorded / "an-answer.json").write_text("{}")
    command = [sys.executable, "-m", "eval.run", "--agent", "v2", "--set", "heldout", "--heldout", str(held),
               "--live", "--recordings", str(recorded), "--out", str(tmp_path / "out")]
    result = subprocess.run(command, cwd=run.CASES_DIR.parents[1], capture_output=True, text=True)
    assert result.returncode != 0 and "already been run" in result.stderr
    assert not (tmp_path / "out").exists()


def test_a_runs_meta_file_does_not_depend_on_the_python_that_wrote_it(tmp_path, monkeypatch):
    """Python 3.12 sums floats more exactly than 3.11, so a replay on another Python changed the last digits
    of a committed meta.json. Metrics are written to 9 places, which both give the same."""
    monkeypatch.setattr(run.score, "metrics", lambda results: {"wrong_action_rate": 0.1 + 0.2, "passed": 2})
    cases = run.load_cases(run.CASES_DIR / "dev.jsonl")[:1]
    run.run_set(cases, run.AGENTS["oracle"], None, label="x", out=tmp_path, repeats=2)
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["metrics"][0]["wrong_action_rate"] == 0.3
    assert meta["summary"]["mean"]["wrong_action_rate"] == 0.3
    assert meta["metrics"][0]["passed"] == 2
