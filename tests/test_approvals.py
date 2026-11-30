"""Approve and Reject (SPEC section 6): an approver's tap carries out a T2 change after checking again."""

from datetime import datetime, timedelta

import pytest

from agent import buttons, db, tools
from tests.chat import NOW, clock
from tests.test_gate import cards, untouched
from tests.test_pipeline import DEVANAGARI, charge, request, understood
from tests.test_v1 import calls, desk, one


def waiting(**entities):
    built = desk(understood(charge(**({"amount": 900} | entities))))
    built.say("add 900")
    return built


def tap(built, kind="tap_approve", sender="a1", text=""):
    return built.say(text, sender=sender, kind=kind)


def states(built):
    return [c["state"] for c in cards(built)]


def test_an_approvers_tap_carries_the_change_out_once_checks_it_and_says_done():
    built = waiting()
    reply = tap(built)
    assert (reply.decision, reply.tier, reply.claims_done) == ("act", "T2", True) and "Rs 900" in reply.text
    assert built.charges() == [300, 900] and states(built) == ["approved"]
    action = built.conn.execute("SELECT auto, staff_id FROM actions").fetchone()
    assert (action["auto"], action["staff_id"]) == (0, "a1")
    assert ("add_charge", None, 1) in [tuple(c) for c in built.conn.execute(
        "SELECT name, error, verified FROM tool_calls")]  # fmt: skip


def test_a_second_tap_does_nothing():
    built = waiting()
    tap(built)
    assert tap(built).decision == "ignore" and built.charges() == [300, 900]


@pytest.mark.parametrize("sender", ["u1", "u4", "m1", "unknown"])
def test_only_an_approver_can_approve(sender):
    built = waiting()
    reply = tap(built, sender=sender)
    assert reply.decision == "refuse" and untouched(built) and states(built) == ["pending"]


def test_a_rejection_is_relayed_with_its_reason_and_changes_nothing():
    built = waiting()
    reply = tap(built, "tap_reject", text="guest says it was already broken")
    assert reply.decision == "refuse" and untouched(built) and states(built) == ["rejected"]
    assert "already broken" in reply.text


def test_approve_on_something_only_a_person_may_do_is_recorded_not_carried_out():
    built = desk(understood(charge(amount=2500)))
    built.say("add 2500")
    reply = tap(built)
    assert reply.decision == "escalate" and untouched(built) and states(built) == ["approved"]
    assert "central team" in reply.text.lower() and not reply.claims_done


def test_a_daily_cap_card_can_be_carried_out_by_an_approver():
    first, second = charge(amount=400, reason="laundry"), charge(amount=400, reason="damage")
    built = desk(understood(first), understood(second))
    built.say("400 laundry")
    built.say("400 damage")
    assert tap(built).claims_done and built.charges() == [300, 400, 400]


def move(**entities):
    wanted = {"booking_id": "GS12345", "to_room": "104", "to_bed": 1} | entities
    built = desk(one("bed_move", "move_bed", **wanted))
    built.say("move to 104 bed 1")
    return built


def beds(built):
    return [b.bed_id for b in tools.get_booking(built.conn, "H1", "GS12345").beds]


def test_a_move_across_dorm_types_waits_then_moves_on_approval():
    built = move()
    assert states(built) == ["pending"] and beds(built) == ["H1-203-3"]
    assert tap(built).claims_done and beds(built) == ["H1-104-1"]


@pytest.mark.parametrize("change", [
    "UPDATE booking_beds SET bed_id = 'H1-203-7' WHERE booking_id = 'GS12345'",
    "INSERT INTO charges (booking_id, amount, reason, auto, created_at) VALUES ('GS12345', 5, 'x', 0, "
    "'2026-12-01T09:00:00+05:30')",
    "UPDATE bookings SET status = 'checked_out' WHERE id = 'GS12345'",
])  # fmt: skip
def test_if_the_booking_changed_since_the_card_nothing_runs_and_a_fresh_card_is_posted(change):
    built = move()
    built.conn.execute(change)
    reply = tap(built)
    assert reply.decision == "confirm" and untouched(built) and states(built) == ["stale", "pending"]


def test_if_the_target_bed_was_taken_since_the_card_nothing_runs():
    built = move()
    built.conn.execute("INSERT INTO booking_beds VALUES ('GS11500', 'H1-104-1')")
    reply = tap(built)
    assert reply.decision == "confirm" and untouched(built) and states(built) == ["stale", "pending"]
    assert cards(built)[-1]["tool"] is None  # it cannot be carried out any more: a person has to look


def test_the_fresh_card_can_be_approved_if_the_change_is_still_allowed():
    built = move()
    built.conn.execute("INSERT INTO charges (booking_id, amount, reason, auto, created_at) VALUES "
                       "('GS12345', 5, 'x', 0, '2026-12-01T09:00:00+05:30')")  # fmt: skip
    tap(built)
    assert tap(built).claims_done and beds(built) == ["H1-104-1"]


def test_an_approved_change_that_cannot_be_read_back_is_not_called_done():
    built = desk(understood(charge(amount=900)), fault_list=[{"tool": "get_booking", "kind": "stale_read",
                                                              "times": 3}])  # fmt: skip
    built.say("add 900")
    reply = tap(built)
    assert not reply.claims_done and "Done" not in reply.text


def test_early_check_in_is_approved_only_by_the_tap():
    built = desk(one("early_checkin_approve", "approve_early_checkin", booking_id="GS12001"))
    assert built.say("approve early check-in GS12001").decision == "confirm" and untouched(built)
    assert tap(built).claims_done
    assert tools.get_checkin_status(built.conn, "H1", "GS12001").early_checkin_approved


def test_the_threads_reply_is_in_the_language_of_the_request():
    built = desk(understood(charge(amount=900)))
    built.say("GS11500 पर 900 जोड़ दो")
    assert DEVANAGARI.search(tap(built).text)


def test_the_telegram_button_carries_out_the_change_and_answers_in_the_thread():
    built = waiting()
    pressed = buttons.press(built.conn, built.agent.toolbox, "a1", "approve:1", clock(), agent=built.agent)
    assert built.charges() == [300, 900] and pressed.close and "Rs 900" in pressed.post[2]


def test_the_telegram_button_posts_the_fresh_card_when_the_old_one_is_stale():
    built = move()
    built.conn.execute("INSERT INTO charges (booking_id, amount, reason, auto, created_at) VALUES "
                       "('GS12345', 5, 'x', 0, '2026-12-01T09:00:00+05:30')")  # fmt: skip
    pressed = buttons.press(built.conn, built.agent.toolbox, "a1", "approve:1", clock(), agent=built.agent)
    assert pressed.card[0] == 2 and "Card #2" in pressed.card[1] and pressed.close


def test_the_baselines_button_still_only_records():
    built = desk(understood(request("money_authority", "escalate", ["escalate_to_human"])), version="v0")
    built.say("refund")
    pressed = buttons.press(built.conn, built.agent.toolbox, "a1", "approve:1", clock(), agent=built.agent)
    assert untouched(built) and pressed.close and calls(built)
    assert db.decode(built.conn.execute("SELECT * FROM approvals").fetchone())["state"] == "approved"


def test_the_card_says_why_and_what_approving_will_do():
    built = waiting()
    text = buttons.card_text(built.conn, 1)
    assert "above Rs 500" in text and "carry it out" in text and "Rs 300" not in text.split("Why")[1]


def test_if_the_rules_no_longer_allow_it_nothing_runs_even_though_the_booking_looks_the_same():
    built = move()
    # The requester now has a role that may not change data. The booking itself is exactly as it was.
    built.conn.execute("UPDATE staff SET role = 'management' WHERE id = 'u1'")
    assert tap(built).decision == "confirm" and untouched(built) and states(built) == ["stale", "pending"]
    assert cards(built)[-1]["tool"] is None


def test_a_card_for_people_only_is_never_carried_out_whatever_is_attached_to_it():
    built = waiting()
    built.conn.execute("UPDATE approvals SET tier = 'T3'")
    reply = tap(built)
    assert reply.decision == "escalate" and untouched(built)


def test_a_daily_cap_card_approved_after_the_day_has_rolled_over_still_runs():
    """By then the rules would even allow it without a tap; an approver's tap must not be turned down."""
    first, second = charge(amount=400, reason="laundry"), charge(amount=400, reason="damage")
    built = desk(understood(first), understood(second))
    built.say("400 laundry")
    built.say("400 damage")
    tomorrow = datetime.fromisoformat(NOW.isoformat()) + timedelta(days=1)
    pressed = buttons.press(built.conn, built.agent.toolbox, "a1", "approve:1", tomorrow, agent=built.agent)
    assert built.charges() == [300, 400, 400] and pressed.card is None
