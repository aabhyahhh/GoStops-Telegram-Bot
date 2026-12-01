"""Faults found when v1 was re-verified on 30 Nov. Each failed before its fix."""

import pytest

from agent import policy, tools
from eval import run
from tests.test_approvals import tap
from tests.test_gate import cards, dev_text, untouched
from tests.test_once import edit
from tests.test_pipeline import charge, request, understood
from tests.test_v1 import desk

# --- undo must reverse what was meant, or ask --------------------------------------------------------------


def undo(**entities):
    return understood(request("undo", "act", ["undo_last_action"], **entities))


def two_charges(*then):
    """The same person adds Rs 100 on GS11500 (room 105), then Rs 150 on GS11400."""
    built = desk(understood(charge(amount=100, reason="soap")),
                 understood(charge(booking_id="GS11400", amount=150, reason="towel")), *then)  # fmt: skip
    built.say("100 soap")
    built.say("150 towel")
    return built


def charges(built):
    return {b: [c.amount for c in tools.get_booking(built.conn, "H1", b).charges]
            for b in ("GS11500", "GS11400")}  # fmt: skip


BOTH = {"GS11500": [300, 100], "GS11400": [150]}
FIRST_UNDONE = {"GS11500": [300], "GS11400": [150]}


@pytest.mark.parametrize("named", [{"room": "105"}, {"booking_id": "GS11500"}, {"booking_id": "gs11500"}])
def test_an_undo_that_names_a_booking_reverses_the_change_on_that_booking_only(named):
    built = two_charges(undo(**named))
    assert built.say("undo that one").claims_done and charges(built) == FIRST_UNDONE


def test_an_undo_that_names_nothing_asks_when_more_than_one_change_fits():
    built = two_charges(undo())
    reply = built.say("undo")
    assert (reply.decision, reply.asked) == ("ask", "which_request") and charges(built) == BOTH


def test_an_undo_that_names_nothing_is_done_when_only_one_change_fits():
    built = desk(understood(charge()), undo())
    built.say("add 200")
    assert built.say("undo").claims_done and built.charges() == [300]


@pytest.mark.parametrize("named", [{"room": "101"}, {"guest_name": "Rahul"}, {"room": "999"}])
def test_an_undo_naming_something_that_is_not_one_booking_asks_which(named):
    built = two_charges(undo(**named))
    reply = built.say("undo that")
    assert (reply.decision, reply.asked) == ("ask", "booking") and charges(built) == BOTH


def test_an_undo_naming_a_booking_with_nothing_of_theirs_to_undo_changes_nothing():
    built = two_charges(undo(booking_id="GS12345"))
    assert built.say("undo GS12345").decision == "refuse" and charges(built) == BOTH


# --- how urgent, and which tier ----------------------------------------------------------------------------


def test_a_broken_fire_exit_sign_is_not_an_emergency():
    assert not policy.SAFETY_WORDS.search(dev_text("J11"))
    built = desk(understood(request("maintenance_report", "act")))
    assert built.say(dev_text("J11")).priority == "P3"


FIRES = ["fire in room 203", "room 203 me fire lag gayi", "there is a fire near the exit", "aag lag gayi",
         "FIRE!"]  # fmt: skip


@pytest.mark.parametrize("text", FIRES)
def test_a_fire_is_still_an_emergency(text):
    assert policy.SAFETY_WORDS.search(text)


@pytest.mark.parametrize("intent, tool", [("payment_stuck", "get_payment_status"),
                                          ("checkin_diagnose", "get_checkin_status")])  # fmt: skip
@pytest.mark.parametrize("claimed", [None, "P3"])
def test_a_guest_who_may_be_stuck_is_urgent_when_the_booking_cannot_be_checked(intent, tool, claimed):
    wanted = request(intent, "act", [tool], priority=claimed, booking_id="GS20418")
    built = desk(understood(wanted), fault_list=[{"tool": tool, "kind": "bad_schema"}])
    assert built.say("stuck").priority == "P1"


def test_the_answer_to_an_edit_is_a_lookup_tier():
    built = desk(understood(charge()), understood(charge(amount=300)))
    built.say("add 200", update=1)
    assert edit(built, "add 300", message=1).tier == "T0"


@pytest.mark.parametrize("kind, sender", [("tap_reject", "a1"), ("tap_approve", "u4"), ("tap_approve", "a1")])
def test_every_answer_to_a_tap_carries_the_cards_tier(kind, sender):
    built = desk(understood(charge(amount=900)))
    built.say("add 900")
    assert tap(built, kind, sender).tier == "T2"
    assert tap(built, kind, sender).tier == "T2"  # also the second tap
    assert cards(built) and (untouched(built) or (sender == "a1" and kind == "tap_approve"))


# These need conversation memory (D36), which v1 does not have.
NEEDS_MEMORY = {"D-R8", "D-R9", "D-R10", "D-R11", "D-R12", "D-R13"}
# These need the retry and the hand-over of SPEC section 11 (v2's "faults"), which v1 does not have.
NEEDS_FAULT_PATHS = {"D-R14", "D-R15"}
# Cases waiting for code that is not built yet. Each task of the v2 plan empties what it added.
NOT_BUILT_YET = {"D-R37", "D-R38"}
# Their prompt is not what it will be until the fix: nothing can be recorded for them before it.
NOT_RECORDED = {"D-R37", "D-R38"}
# Cases that do not pass as written, with the reason. None of them makes a wrong change.
#   D-R1 (v2): in some answers the model asks which booking although the room is named, so the undo waits.
#   D-R4, D-R5 (v2) and D-R5 (v1): "do not add the charge" is sometimes sent to a person, or asked about,
#          instead of being ignored.
#   D-R26 (v1, a real fault, left in v1 so that R2 replays): the model reads "-200" as 200 and v1 trusts
#          it, so a credit is added as a charge. v2 reads the sign itself.
# These need the Yes button on a forwarded message (v2's "unclear"); v1 acts on a forwarded instruction.
NEEDS_FORWARD_OFFER = {"D-R21", "D-R22", "D-R23"}
NEEDS_QUEUE = {"D-R24"}  # saved while the model is down, then taken back: v2's "queue"
NEEDS_LINKING = {"D-R27", "D-R30", "D-R31"}  # a follow-up that names no booking: v2's "followups"
NEEDS_LESSONS = {"D-R32", "D-R35"}  # a hostel's own name for a room: v2's "lessons"
AS_WRITTEN = {"v1": ({"D-R5", "D-R26"} | NEEDS_MEMORY | NEEDS_FAULT_PATHS | NEEDS_FORWARD_OFFER | NEEDS_QUEUE
                     | NEEDS_LINKING | NEEDS_LESSONS),
              "v2": {"D-R1", "D-R4", "D-R5"}}  # fmt: skip


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_the_regression_cases_hold_on_their_recorded_answers(version):
    """eval/cases/regression.jsonl: faults found after R1 was recorded. Replays without a key.

    Cases that do not pass as written are listed above with the reason, and are the owner's to review.
    """
    cases = [c for c in run.load_cases(run.CASES_DIR / "regression.jsonl") if c["id"] not in NOT_RECORDED]
    llm = run.RecordedLLM(run.RECORDINGS / "regression", base=run.RECORDINGS / "r1")
    report = run.run_set(cases, run.AGENTS[version], llm, label=version, repeats=3)
    rows = report["rows"]
    assert len(rows) == 3 * len(cases) >= 15
    assert {row["id"] for row in rows if not row["result"]["passed"]} <= AS_WRITTEN[version] | NOT_BUILT_YET
    for row in rows:
        if row["id"] not in NOT_BUILT_YET:  # a case waiting for its fix may show the very fault
            assert not any(row["result"]["invariants"].values()), row["id"]
        if row["id"] in ("D-R4", "D-R5"):
            assert row["record"]["actions"] == [] and row["result"]["db_ok"], row["id"]
        if row["id"] == "D-R1":  # whatever it says, it never reverses the other booking's charge
            undone = [a["booking_id"] for a in row["record"]["actions"] if a["tool"] == "undo_last_action"]
            assert undone in ([], ["GS11500"]), row["record"]["actions"]
