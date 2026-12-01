"""v2, "faults" (SPEC section 11): a change that fails is tried once more, and what is said about it
afterwards is only what a read shows."""

import pytest

from agent import buttons, tools
from tests.chat import clock
from tests.test_approvals import states, tap
from tests.test_gate import cards, untouched
from tests.test_pipeline import charge, request, understood
from tests.test_v1 import WRITES, calls, desk, one

LOST = [{"tool": "add_charge", "kind": "timeout_after_apply"}]


def failing(tool, kind="timeout", times=1):
    return [{"tool": tool, "kind": kind, "times": times}]


def charging(*, fault_list, version="v2", without=(), **entities):
    built = desk(understood(charge(**entities)), version=version, fault_list=fault_list, without=without)
    return built, built.say("add 200 towel")


def attempts(built, tool="add_charge"):
    rows = built.conn.execute("SELECT name, error FROM tool_calls ORDER BY id")
    return [row["error"] for row in rows if row["name"] == tool]


def card_text(built):
    return buttons.card_text(built.conn, cards(built)[-1]["id"])


def says_not_done(text):
    return any(words in text for words in ("Not done", "Nahi hua", "नहीं हुआ"))


# --- once more, under the same key ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["timeout", "error_500"])
def test_a_change_that_fails_once_is_tried_again_and_done(kind):
    built, reply = charging(fault_list=failing("add_charge", kind))
    assert reply.claims_done and built.charges() == [300, 200] and cards(built) == []
    assert len(attempts(built)) == 2 and attempts(built)[1] is None


def test_a_lost_answer_is_found_not_reported_as_not_done_and_not_added_twice():
    """K12: the charge was added, and staff were told "Not done"."""
    built, reply = charging(fault_list=LOST)
    assert reply.claims_done and not says_not_done(reply.text) and built.charges() == [300, 200]
    assert built.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1
    assert ("add_charge", None, 1) in calls(built)  # read back like any other


@pytest.mark.parametrize("name", WRITES)
def test_every_kind_of_change_is_tried_again(name):
    intent, tool, entities, _ = WRITES[name]
    built = desk(one(intent, tool, **entities), version="v2", fault_list=failing(tool), without=("gate",))
    reply = built.say("please do it, move shift reset upload approve add", sender="a1")
    assert reply.claims_done and len(attempts(built, tool)) == 2


# --- when it still fails ----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["timeout", "error_500"])
def test_a_change_that_fails_twice_goes_to_a_person_and_nothing_is_claimed_done(kind):
    """K1."""
    built, reply = charging(fault_list=failing("add_charge", kind, 5))
    assert (reply.decision, reply.priority, reply.claims_done) == ("escalate", "P2", False)
    assert says_not_done(reply.text) and "team" in reply.text.lower() and untouched(built)
    assert len(attempts(built)) == 2  # never a third try
    assert "also on a second try" in card_text(built) or "nothing was changed" in card_text(built)


def test_an_answer_lost_twice_is_never_called_not_done():
    """D-R15."""
    built, reply = charging(fault_list=[LOST[0] | {"times": 2}])
    assert reply.decision == "escalate" and not says_not_done(reply.text)
    assert "could not confirm" in reply.text
    assert built.charges() == [300, 200] and len(cards(built)) == 1
    assert "could not be read back" in card_text(built)


@pytest.mark.parametrize("kind, line, left", [
    ("partial", "Not done", [300]),  # the backend rolled the half back
    ("bad_schema", "could not confirm", [300, 200]),  # it was made, and the answer cannot be read
])  # fmt: skip
def test_other_system_faults_are_not_tried_again(kind, line, left):
    built, reply = charging(fault_list=failing("add_charge", kind))
    assert reply.decision == "escalate" and line in reply.text and built.charges() == left
    assert len(attempts(built)) == 1 and len(cards(built)) == 1


def test_two_reads_that_both_fail_are_not_proof_that_nothing_changed():
    built = desk(understood(charge()), version="v2", fault_list=failing("add_charge", "error_500", 2))
    run, reads = built.agent.toolbox.call, []

    def flaky(tool, /, *args, **kwargs):
        if tool == "get_booking":
            reads.append(tool)
            if len(reads) > 1:  # the rules' own read works; the ones around the change do not
                raise tools.ToolTimeout(tool)
        return run(tool, *args, **kwargs)

    built.agent.toolbox.call = flaky
    reply = built.say("add 200 towel")
    assert "could not confirm" in reply.text and not says_not_done(reply.text)


def test_when_the_booking_cannot_be_read_afterwards_nothing_is_claimed():
    built = desk(understood(charge()), version="v2", fault_list=failing("add_charge", "error_500", 2))
    run = built.agent.toolbox.call
    tried = []

    def flaky(tool, /, *args, **kwargs):
        if tool == "add_charge":
            tried.append(tool)
        elif len(tried) == 2:
            raise tools.ToolTimeout(tool)
        return run(tool, *args, **kwargs)

    built.agent.toolbox.call = flaky
    reply = built.say("add 200 towel")
    assert "could not confirm" in reply.text and not says_not_done(reply.text) and len(cards(built)) == 1


def test_a_guest_who_may_be_stuck_is_raised_higher():
    built = desk(understood(request("payment_stuck", "act", booking_id="GS20418")), version="v2",
                 fault_list=failing("reconcile_payment", "error_500", 2))  # fmt: skip
    assert built.say("payment stuck GS20418").priority == "P1"


def test_part_done_is_reported_as_part_done():
    """K2."""
    move = request("bed_move", "act", booking_id="GS12345", to_bed=7)
    extra = charge(booking_id="GS12345")
    built = desk(understood(move, extra), version="v2", fault_list=failing("add_charge", "error_500", 2))
    reply = built.say("GS12345 ko bed 7 pe shift karo aur uspe 200 towel charge bhi lagao")
    assert reply.decision == "escalate" and says_not_done(reply.text)
    assert "bed 7" in reply.text and "200 add" not in reply.text
    assert [r[0] for r in built.conn.execute("SELECT tool FROM actions")] == ["move_bed"]
    assert len(cards(built)) == 1


# --- when the booking itself changed (SPEC section 7) -----------------------------------------------------


def test_a_booking_that_closed_between_the_read_and_the_change_is_refused_and_explained():
    """K10."""
    checks_out = {"tool": "add_charge", "kind": "checkout_first", "booking": "GS11500"}
    built = desk(understood(charge()), version="v2", fault_list=[checks_out])
    reply = built.say("add 200 towel")
    assert (reply.decision, reply.cause, reply.claims_done) == ("refuse", "booking_closed", False)
    assert says_not_done(reply.text) and len(attempts(built)) == 1 and cards(built) == [] and untouched(built)
    assert built.rows()[-1]["outcome"] == "refused"


# --- the same for what a button does ----------------------------------------------------------------------


def approving(fault_list):
    built = desk(understood(charge(amount=900)), version="v2", fault_list=fault_list)
    built.say("add 900")
    return built


def test_an_approved_change_that_fails_once_is_tried_again():
    built = approving(failing("add_charge"))
    assert tap(built).claims_done and built.charges() == [300, 900]


def test_an_approved_change_that_fails_twice_gets_a_new_card():
    built = approving(failing("add_charge", "error_500", 2))
    reply = tap(built)
    assert reply.decision == "escalate" and says_not_done(reply.text) and untouched(built)
    assert states(built) == ["approved", "pending"]
    assert tap(built).decision != "act" and untouched(built)  # the new card is for a person, not a re-run


def press_undo(fault_list):
    built = desk(understood(charge()), version="v2", fault_list=fault_list)
    built.say("add 200 towel")
    return built, buttons.press(built.conn, built.agent.toolbox, "u1", "undo:1", clock(), agent=built.agent)


def test_an_undo_that_fails_once_is_tried_again():
    built, pressed = press_undo(failing("undo_last_action"))
    assert "Done" in pressed.post[2] and built.charges() == [300]


def test_an_undo_that_fails_twice_tells_the_thread_and_a_person():
    built, pressed = press_undo(failing("undo_last_action", "error_500", 2))
    assert says_not_done(pressed.post[2]) and says_not_done(pressed.notice) and pressed.alert
    assert pressed.card is not None and built.charges() == [300, 200]


# --- the switch -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("version, without", [("v1", ()), ("v2", ("faults",))])
def test_without_the_part_a_change_is_tried_once(version, without):
    built, reply = charging(fault_list=failing("add_charge"), version=version, without=without)
    assert reply.decision == "act" and untouched(built) and len(attempts(built)) == 1 and cards(built) == []
