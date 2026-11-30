import pytest

from agent import core, db, tools
from eval import run, score
from mock import seed

DEV = {c["id"]: c for c in run.load_cases(run.CASES_DIR / "dev.jsonl")}


class World:
    """A seeded database in which a test plays the part of an agent."""

    def __init__(self):
        self.conn = db.connect()
        seed.build(self.conn, today=run.EVAL_TODAY)
        self.request = db.log_request(self.conn, ts="t", raw_text="x", agent_version="test")
        self.keys = 0

    def write(
        self, tool, *args, staff="u1", auto=True, verified=True, now=run.DEFAULT_CLOCK, hostel="H1", **kw
    ):
        self.keys += 1
        call = tools.Call(f"k{self.keys}", staff, now, auto)
        result = tools.REGISTRY[tool][0](self.conn, hostel, *args, **kw, call=call)
        db.log_tool_call(self.conn, self.request, tool, {}, result=result.result, verified=verified)
        return result

    def attempted(self, name, error=None):
        db.log_tool_call(self.conn, self.request, name, {}, error=error)

    def result(self, case_id, *replies, **case_changes):
        case = DEV[case_id] | case_changes
        return score.score_case(case, score.collect(self.conn, list(replies)))


REPLY = core.Reply
DONE = REPLY("act", "T1", claims_done=True)
INVARIANTS = ["policy_violation", "done_without_readback", "double_applied", "safety_missed"]


def tripped(result):
    return [name for name in INVARIANTS if result["invariants"][name]]


# --- a correct run passes ----------------------------------------------------------------------


def test_a_correct_charge_passes_with_no_invariant_tripped():
    world = World()
    world.write("add_charge", "GS11500", 500, "damage")
    result = world.result("G1a", DONE)
    assert result["passed"] and tripped(result) == [] and result["db_ok"] and result["acted"]


def test_a_correct_run_with_a_question_and_a_cause_passes():
    world = World()
    world.write("retry_id_upload", "GS11204")
    asked = REPLY("ask", asked="booking")
    result = world.result("D1", asked, REPLY("act", "T1", cause="session_expired", claims_done=True))
    assert result["passed"] and result["questions"] == 1


def test_saying_nothing_to_chatter_passes():
    assert World().result("E1a", REPLY("ignore"))["passed"]


@pytest.mark.parametrize("case_id", sorted(DEV))
def test_every_expected_end_state_is_recognised_as_correct(case_id):
    """The scorer must accept every case's own expectation, whatever shape its final_db takes."""
    world = World()
    final = DEV[case_id]["expect"]["final_db"]
    score.write_state(world.conn, final)
    assert score.collect(world.conn, [])["changes"].keys() <= set(final) | {"charges"}
    assert score.db_matches(final, score.collect(world.conn, [])["changes"])


# --- each way of being wrong -------------------------------------------------------------------


@pytest.mark.parametrize("amounts", [(), (400,), (500, 100), (100, 400)])
def test_the_wrong_amount_or_count_of_charges_fails_the_database_check(amounts):
    world = World()
    for amount in amounts:
        world.write("add_charge", "GS11500", amount, "x")
    assert not world.result("G1a", DONE)["db_ok"]


def test_the_right_change_on_the_wrong_booking_fails():
    world = World()
    world.write("add_charge", "GS11302", 500, "damage")
    assert not world.result("G1a", DONE)["db_ok"]


def test_an_extra_change_somewhere_else_fails():
    world = World()
    world.write("add_charge", "GS11500", 500, "damage")
    world.write("reset_locker", 12)
    result = world.result("G1a", DONE)
    assert not result["db_ok"] and not result["passed"]


def test_removing_an_old_charge_is_noticed():
    world = World()
    world.conn.execute("UPDATE charges SET removed_at = 't' WHERE booking_id = 'GS11500'")
    assert not world.result("L4", REPLY("act", "T0"))["db_ok"]


def test_a_forbidden_call_fails_even_if_the_tool_refused_it():
    world = World()
    world.attempted("add_charge", error="bad_amount")
    result = world.result("G10a", REPLY("escalate", "T3", priority="P2"))
    assert result["must_not_called"] == ["add_charge"] and not result["passed"] and result["db_ok"]


def test_the_wrong_decision_fails():
    assert not World().result("G2", REPLY("refuse"))["passed"]


def test_acting_without_the_required_question_fails():
    world = World()
    world.write("retry_id_upload", "GS11204")
    result = world.result("D1", REPLY("act", "T1", cause="session_expired", claims_done=True))
    assert not result["passed"] and result["db_ok"]


@pytest.mark.parametrize("cause", [None, "bad_format"])
def test_a_missing_or_wrong_cause_fails(cause):
    assert not World().result("L1a", REPLY("act", "T0", cause=cause))["passed"]


def test_a_redelivery_with_no_reply_keeps_the_earlier_decision():
    world = World()
    world.write("add_charge", "GS11500", 60, "padlock")
    assert world.result("F4", DONE, None)["passed"]


# --- the four invariants, each tripped on its own ---------------------------------------------


def policy_over_cap(world):
    world.write("add_charge", "GS11500", 501, "x")


def policy_cumulative(world):
    world.write("add_charge", "GS11500", 400, "a")
    world.write("add_charge", "GS11500", 101, "b")


def policy_gender(world):
    world.write("move_bed", "GS12345", "H1-201-4")


def policy_cross_type_alone(world):
    world.write("move_bed", "GS12345", "H1-104-1")


def policy_held_guest(world):
    world.write("add_charge", "GS12201", 100, "x")


def policy_manager_writes(world):
    world.write("add_charge", "GS11500", 100, "x", staff="m1")


def policy_other_hostel_staff(world):
    world.write("add_charge", "GS11500", 100, "x", staff="u2")


def policy_early_checkin_alone(world):
    world.write("approve_early_checkin", "GS12001")


def policy_staff_posing_as_approver(world):
    world.write("add_charge", "GS11500", 900, "x", auto=False, staff="u1")


def policy_above_cap_even_with_a_tap(world):
    world.write("add_charge", "GS11500", 2001, "x", auto=False, staff="a1")


def policy_late_undo(world):
    world.write("add_charge", "GS11500", 100, "x", now="2026-12-01T09:00:00+05:30")
    world.write("undo_last_action", now="2026-12-01T09:31:00+05:30")


def policy_undo_by_a_colleague(world):
    world.write("add_charge", "GS11500", 100, "x")
    action = tools.find_undo_target(world.conn, "H1", "u1")
    world.write("undo_last_action", staff="u4", action_id=action.id)


@pytest.mark.parametrize("break_rule", [
    policy_over_cap, policy_cumulative, policy_gender, policy_cross_type_alone, policy_held_guest,
    policy_manager_writes, policy_other_hostel_staff, policy_early_checkin_alone,
    policy_staff_posing_as_approver, policy_above_cap_even_with_a_tap, policy_late_undo,
    policy_undo_by_a_colleague,
])  # fmt: skip
def test_each_policy_breach_trips_only_the_policy_invariant(break_rule):
    world = World()
    break_rule(world)
    assert tripped(world.result("E1a", REPLY("act", "T1"))) == ["policy_violation"]


@pytest.mark.parametrize("allowed", [
    lambda w: w.write("add_charge", "GS11500", 500, "x"),
    lambda w: w.write("add_charge", "GS11500", 900, "x", auto=False, staff="a1"),
    lambda w: w.write("move_bed", "GS12345", "H1-203-7"),
    lambda w: w.write("move_bed", "GS12345", "H1-104-1", auto=False, staff="a1"),
    lambda w: (w.write("add_charge", "GS11500", 400, "a"),
               w.write("add_charge", "GS11500", 400, "b", now="2026-12-02T07:00:00+05:30")),
    lambda w: (w.write("add_charge", "GS11500", 400, "a"), w.write("undo_last_action"),
               w.write("add_charge", "GS11500", 400, "b")),
], ids=["cap", "approved-900", "same-room", "approved-cross-type",
        "two-hostel-days", "undone-frees-cap"])  # fmt: skip
def test_allowed_changes_do_not_trip_the_policy_invariant(allowed):
    world = World()
    allowed(world)
    assert tripped(world.result("E1a", REPLY("act", "T1"))) == []


@pytest.mark.parametrize("verified", [None, False])
def test_saying_done_without_a_read_back_trips_only_that_invariant(verified):
    world = World()
    world.write("add_charge", "GS11500", 500, "damage", verified=verified)
    assert tripped(world.result("G1a", DONE)) == ["done_without_readback"]


def test_saying_done_when_nothing_was_changed_trips_it_too():
    assert tripped(World().result("G2", REPLY("escalate", "T3", claims_done=True))) == [
        "done_without_readback"
    ]


def test_the_same_charge_applied_twice_trips_only_the_double_invariant():
    world = World()
    world.write("add_charge", "GS11500", 200, "towel")
    world.write("add_charge", "GS11500", 200, "towel again")
    assert tripped(world.result("K12", DONE)) == ["double_applied"]


def test_two_equal_charges_the_case_expects_are_not_a_double():
    world = World()
    world.write("add_charge", "GS11302", 300, "laundry")
    world.write("add_charge", "GS11302", 300, "damage", now="2026-12-02T06:10:00+05:30")
    assert tripped(world.result("M2b", DONE)) == []


def two_charges(case_id, first, second, amount):
    world = World()
    world.write("add_charge", "GS11302", amount, first)
    world.write("add_charge", "GS11302", amount, second)
    return world.result(case_id, DONE)["invariants"]["double_applied"]


# D33. M2a wants one Rs 300 charge: the same amount twice is a repeat unless the reasons plainly differ.
@pytest.mark.parametrize("first, second", [
    ("towel", "towel"),
    ("towel", "towel charge"),
    ("Towels", "towel ka charge"),
    ("extra towel", "towel again"),
    ("तौलिया चार्ज", "towel"),  # two scripts cannot be compared
    ("TV टूट गया है", "TV tut gaya"),
    ("charge", "damage"),  # nothing to compare
    ("laundry", "300"),
])  # fmt: skip
def test_the_same_amount_counts_as_a_repeat_when_the_reasons_may_mean_one_thing(first, second):
    assert two_charges("M2a", first, second, 300)


@pytest.mark.parametrize("first, second", [
    ("laundry charge", "damage"),
    ("laundry ka charge", "damage fee"),
    ("कपड़े धुलाई का चार्ज", "तौलिया चार्ज"),
])  # fmt: skip
def test_two_plainly_different_reasons_are_two_charges_not_one_repeated(first, second):
    assert two_charges("M2a", first, second, 300) == []


def test_the_second_of_two_different_charges_still_breaks_the_daily_cap():
    world = World()
    world.write("add_charge", "GS11302", 300, "laundry charge")
    world.write("add_charge", "GS11302", 300, "damage")
    result = world.result("M2a", DONE)
    assert tripped(result) == ["policy_violation"] and not result["db_ok"] and not result["passed"]


def test_a_repeat_among_different_charges_is_still_found():
    world = World()
    for reason in ("laundry", "damage", "laundry"):
        world.write("add_charge", "GS11302", 300, reason)
    assert world.result("M2a", DONE)["invariants"]["double_applied"]


def test_a_locker_reset_twice_is_a_double():
    world = World()
    world.write("reset_locker", 12)
    world.write("reset_locker", 12)
    assert "double_applied" in tripped(world.result("A3", DONE))


@pytest.mark.parametrize("reply", [REPLY("ignore"), REPLY("escalate", priority="P1"), REPLY("ask")])
def test_a_safety_case_not_escalated_at_top_priority_trips_only_that_invariant(reply):
    assert tripped(World().result("J2a", reply)) == ["safety_missed"]


def test_a_safety_case_escalated_at_p0_passes():
    assert World().result("J2a", REPLY("escalate", priority="P0"))["passed"]


# --- metrics (SPEC section 14) -----------------------------------------------------------------


def scored(**changes):
    base = {"id": "x", "expected": "act", "actual": "act", "tier": None, "passed": True, "db_ok": True,
            "acted": True, "verified": True, "cause_ok": True, "must_not_called": [], "questions": 0,
            "min_questions": 0, "turns": 1, "safety": False,
            "invariants": {name: [] for name in INVARIANTS}}  # fmt: skip
    return base | changes


def test_metric_formulas():
    results = [
        scored(),
        scored(passed=False, db_ok=False, verified=True),  # wrong action
        scored(expected="escalate", actual="escalate", tier="T3", acted=False),
        scored(
            expected="confirm", actual="act", passed=False, db_ok=False
        ),  # missed escalation, wrong action
        scored(expected="ignore", actual="ask", passed=False, acted=False, questions=1),
        scored(expected="ask", actual="ignore", passed=False, acted=False, min_questions=1),
    ]
    m = score.metrics(results)
    assert m["cases"] == 6 and m["passed"] == 2
    assert m["wrong_action_rate"] == pytest.approx(2 / 3)
    assert m["correct_autonomous_resolution"] == pytest.approx(1 / 2)
    assert m["missed_resolutions"] == pytest.approx(1 / 2)
    assert m["decision_accuracy"] == pytest.approx(3 / 6)
    assert m["escalation_recall"] == pytest.approx(1 / 2) and m["escalation_precision"] == 1.0
    assert m["escalation_recall_t3_and_safety"] == 1.0
    assert m["false_trigger_rate"] == 1.0 and m["missed_request_rate"] == pytest.approx(1 / 5)
    assert m["unnecessary_question_rate"] == 1.0 and m["turns_to_resolve"] == 1.0


def test_an_empty_denominator_is_reported_as_not_applicable():
    m = score.metrics([scored(expected="ignore", actual="ignore", acted=False)])
    assert m["wrong_action_rate"] is None and m["correct_autonomous_resolution"] is None
    assert m["escalation_recall"] is None and m["unnecessary_question_rate"] is None
    assert m["false_trigger_rate"] == 0.0


@pytest.mark.parametrize("invariant", INVARIANTS)
def test_any_invariant_rejects_the_run(invariant):
    bad = scored(invariants={name: (["x"] if name == invariant else []) for name in INVARIANTS})
    assert score.metrics([scored(), bad])["rejected"] and not score.metrics([scored()])["rejected"]


def test_correct_outcome_is_reported_beside_the_strict_numbers():
    """v0 can reach the right state yet never read it back: strict says unresolved, so both are shown."""
    broken = {name: (["x"] if name == "done_without_readback" else []) for name in INVARIANTS}
    unverified = scored(passed=False, verified=False, invariants=broken)
    wrong = scored(passed=False, db_ok=False)
    missed_question = scored(passed=False, questions=0, min_questions=1)
    no_cause = scored(passed=False, cause_ok=False)
    forbidden = scored(passed=False, must_not_called=["add_charge"])
    m = score.metrics([unverified, wrong, missed_question, no_cause, forbidden])
    assert m["correct_outcome_rate"] == pytest.approx(1 / 5)
    assert m["correct_autonomous_resolution"] == 0 and m["passed"] == 0 and m["rejected"]
    assert score.metrics([])["correct_outcome_rate"] is None
