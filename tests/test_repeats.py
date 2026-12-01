"""v2, "repeats" (SPEC section 7): the same thing asked again makes no second card and no second change."""

from datetime import timedelta

import pytest

from agent import followups, replies
from tests.test_approvals import states, tap
from tests.test_gate import cards, untouched
from tests.test_memory import START, agent, dev, send
from tests.test_pipeline import DEVANAGARI, charge, request, understood

TOWEL = understood(charge())
IRON = understood(request("service_request", "act", room="105", reason="iron"))


def twice(first, second=None, *, minutes=2, sender="u1", **settings):
    built = agent(first, second or first, **settings)
    send(built, "please add 200 towel / bring an iron to 105")
    return built, send(built, "same again, add 200 towel / iron 105", sender, minutes=minutes)


# --- a change made minutes ago ----------------------------------------------------------------------------


def test_the_same_charge_again_within_ten_minutes_is_not_made_twice():
    built, reply = twice(TOWEL)
    assert (reply.decision, reply.claims_done) == ("act", False)
    assert "Already done" in reply.text and "Rs 200" in reply.text
    assert built.charges() == [300, 200] and cards(built) == []


@pytest.mark.parametrize("minutes, repeated", [(10, True), (11, False)])
def test_the_window_is_ten_minutes(minutes, repeated):
    built, reply = twice(TOWEL, minutes=minutes)
    assert ("Already done" in reply.text) is repeated
    assert repeated or reply.asked == "confirm_repeat"  # after it, the same charge is asked about (D31)
    assert built.charges() == [300, 200]


def test_a_colleague_asking_for_the_same_thing_is_a_repeat_too():
    built, reply = twice(TOWEL, sender="u4")
    assert "Already done" in reply.text and built.charges() == [300, 200]


def test_the_same_amount_for_something_else_is_a_new_charge():
    built, reply = twice(understood(charge(amount=100, reason="soap")),
                         understood(charge(amount=100, reason="towel")))  # fmt: skip
    assert reply.claims_done and built.charges() == [300, 100, 100]


def test_the_same_move_again_is_not_made_twice():
    move = understood(request("bed_move", "act", booking_id="GS12345", to_bed=7))
    built, reply = twice(move)
    assert "Already done" in reply.text and not reply.claims_done
    assert built.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1


def test_already_done_is_said_only_while_a_read_still_shows_it():
    built = agent(TOWEL, TOWEL)
    send(built, "add 200 towel")
    built.conn.execute("UPDATE charges SET removed_at = created_at WHERE amount = 200")  # outside the agent
    reply = send(built, "add 200 towel", minutes=2)
    assert "Already done" not in reply.text and reply.claims_done and built.charges() == [300, 200]


def test_a_change_that_was_undone_can_be_asked_for_again():
    built = agent(TOWEL, understood(request("undo", "act")), TOWEL)
    send(built, "add 200 towel")
    send(built, "undo", minutes=1)
    reply = send(built, "add 200 towel", minutes=1)
    assert reply.claims_done and built.charges() == [300, 200]


# --- a card still open ------------------------------------------------------------------------------------


@pytest.mark.parametrize("sender", ["u1", "u4"])
def test_asking_again_while_a_card_is_open_raises_no_second_card(sender):
    """F-O1."""
    built, reply = twice(IRON, sender=sender, minutes=45)
    assert (reply.decision, reply.priority) == ("escalate", "P3") and "Already with the team" in reply.text
    assert len(cards(built)) == 1 and built.rows()[-1]["outcome"] == "escalated"


def test_an_open_approval_card_is_not_raised_twice():
    built, reply = twice(understood(charge(amount=900)))
    assert "Already with the team" in reply.text and len(cards(built)) == 1 and untouched(built)


def test_after_the_card_is_rejected_the_same_ask_gets_a_new_card():
    big = understood(charge(amount=900))
    built = agent(big, big)
    send(built, "add 900")
    tap(built, "tap_reject")
    reply = send(built, "add 900", minutes=2)
    assert "Already" not in reply.text and states(built) == ["rejected", "pending"]


def test_an_approved_change_counts_as_done_for_ten_minutes():
    big = understood(charge(amount=900))
    built = agent(big, big)
    send(built, "add 900")
    tap(built)
    reply = send(built, "add 900", minutes=2)
    assert "Already done" in reply.text and built.charges() == [300, 900]


@pytest.mark.parametrize("first, second", [
    (request("service_request", "act", room="105"), None),  # no reason: could be anything
    (request("service_request", "act", room="105", reason="iron"),
     request("service_request", "act", room="105", reason="breakfast")),
    (request("service_request", "act", room="105", reason="iron"),
     request("service_request", "act", room="204", reason="iron")),
])  # fmt: skip
def test_when_the_details_do_not_clearly_match_it_is_a_new_request(first, second):
    built, reply = twice(understood(first), understood(second or first))
    assert "Already" not in reply.text and len(cards(built)) == 2


def test_a_safety_event_is_raised_every_time():
    hurt = understood(request("safety_event", "escalate", priority="P0", room="105", reason="fall"))
    built, reply = twice(hurt)
    assert reply.priority == "P0" and len(cards(built)) == 2


# --- what the check must not get round --------------------------------------------------------------------


def test_the_models_refusal_still_stands():
    built, reply = twice(TOWEL, understood(charge() | {"action": "refuse"}))
    assert reply.decision == "refuse" and "Already" not in reply.text


def test_staff_who_say_add_it_again_are_not_told_it_is_already_done():
    built, reply = twice(TOWEL, understood(charge(repeat_confirmed=True)))
    assert reply.claims_done and built.charges() == [300, 200, 200]


def test_two_identical_parts_of_one_message_are_asked_about_not_swallowed():
    built = agent(understood(charge(), charge()))
    reply = send(built, "add 200 towel and add 200 towel")
    assert reply.asked == "confirm_repeat" and built.charges() == [300, 200]


# --- the sentence and the switch --------------------------------------------------------------------------


def test_the_reply_is_in_the_senders_language():
    hinglish = understood(charge(), language="hinglish")
    built = agent(hinglish, hinglish)
    send(built, dev("F5"))
    reply = send(built, dev("F5"), minutes=2)
    assert DEVANAGARI.search(reply.text) and built.charges() == [300, 200]
    for language in replies.TEXT:
        assert {"repeat.open", "repeat.done"} <= set(replies.TEXT[language])


@pytest.mark.parametrize("settings", [{"without": ("repeats",)}])
def test_without_the_part_the_same_charge_is_asked_about_as_before(settings):
    built, reply = twice(TOWEL, **settings)
    assert reply.asked == "confirm_repeat" and "Already" not in reply.text


def test_what_makes_two_requests_the_same():
    same = followups.same_ask
    assert same("add_charge", {"amount": 200, "reason": "towel charge"}, "GS1") == same(
        "add_charge", {"amount": 200, "reason": "Towel"}, "GS1")  # fmt: skip
    assert same("add_charge", {"amount": 200}, "GS1") is None
    assert same("add_charge", {"amount": 200, "reason": "towel"}, None) is None
    assert same("service_request", {"room": "105", "reason": "iron"}, None) is not None
    assert same("bed_move", {"booking_id": "GS1"}, "GS1") is None
    assert same("payment_stuck", {}, "GS1") is not None and same("payment_stuck", {}, None) is None
    for never in ("safety_event", "negative_feedback", "other", "status_summary", "undo"):
        assert same(never, {"room": "105", "reason": "x"}, "GS1") is None, never


def test_a_bed_taken_by_someone_else_is_still_said_to_be_taken():
    """Only a bed that a read shows this booking holds is "already done"."""
    move = understood(request("bed_move", "act", booking_id="GS12345", to_bed=7))
    built = agent(move, understood(request("undo", "act")), move)
    send(built, "shift GS12345 to bed 7")
    send(built, "undo", minutes=1)
    built.conn.execute("INSERT INTO booking_beds (booking_id, bed_id) VALUES ('GS11500', 'H1-203-7')")
    reply = send(built, "shift GS12345 to bed 7", minutes=1)
    assert reply.asked == "bed_unavailable" and "Already" not in reply.text


def test_an_undone_change_is_not_offered_as_a_repeat_at_all():
    """The read would also refuse to call it done; this stops it being looked at as one in the first place."""
    built = agent(TOWEL, understood(request("undo", "act")))
    send(built, "add 200 towel")
    key = followups.same_ask("add_charge", {"amount": 200, "reason": "towel"}, "GS11500")
    when = START + timedelta(minutes=2)
    assert followups.find_repeat(built.conn, "H1", 999, key, when).state == "done"
    send(built, "undo")
    assert followups.find_repeat(built.conn, "H1", 999, key, when + timedelta(minutes=1)) is None
