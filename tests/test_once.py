"""v1 acts once: on each Telegram delivery, and on a message however often it is edited (SPEC 7 and 8)."""

import asyncio
from datetime import datetime

import pytest

from agent import bot, core
from tests.chat import OPS_CHAT, clock
from tests.test_bot import Telegram, update
from tests.test_gate import cards, dev_text, untouched
from tests.test_pipeline import DEVANAGARI, Desk, charge, request, understood
from tests.test_v1 import desk


def edit(built, text, message, update_id=99):
    moment = datetime.fromisoformat(built.rows()[0]["ts"])
    return built.agent.handle(core.Event(update_id, message, "hostel", "H1", "u1", "edit", text, moment,
                                         moment))  # fmt: skip


def test_the_same_delivery_a_second_time_is_not_looked_at_again():
    built = desk(understood(charge()))
    built.say("add 200 towel", update=9)
    again = built.say("add 200 towel", update=9)
    assert again is None and len(built.asked) == 1 and len(built.rows()) == 1
    assert built.charges() == [300, 200]


def test_without_that_part_a_second_delivery_is_read_again():
    built = desk(understood(charge()), understood(charge()), without=("once",))
    built.say("add 200 towel", update=9)
    assert built.say("add 200 towel", update=9) is not None and len(built.asked) == 2


def test_the_key_of_a_change_comes_from_the_delivery_so_a_retry_cannot_apply_it_twice():
    built = desk(understood(charge()))
    built.say("add 200 towel", update=9)
    assert "u9" in built.conn.execute("SELECT idempotency_key FROM actions").fetchone()[0]


def test_two_requests_in_one_message_get_two_keys():
    built = desk(understood(charge(), charge(amount=100, reason="soap")))
    built.say("towel and soap", update=9)
    assert built.charges() == [300, 200, 100]


def test_an_edit_after_a_change_changes_nothing_and_says_what_was_already_done():
    built = desk(understood(charge()), understood(charge(amount=300)))
    built.say("add 200 towel", update=1)
    reply = edit(built, "add 300 towel", message=1)
    assert (reply.decision, reply.claims_done) == ("act", False) and built.charges() == [300, 200]
    assert "200" in reply.text and "not changed" in reply.text.lower()


def test_an_edit_of_a_message_waiting_on_a_card_posts_no_second_card():
    built = desk(understood(charge(amount=900)), understood(charge(amount=1000)))
    built.say("add 900", update=1)
    edit(built, "add 1000", message=1)
    assert len(cards(built)) == 1 and untouched(built)


def test_an_edit_of_a_message_that_changed_nothing_is_handled_as_usual():
    asked = understood(request("add_charge", "ask", asked="amount", booking_id="GS11500", reason="towel"))
    built = desk(asked, understood(charge()))
    built.say("add towel", update=1)
    assert edit(built, "add 200 towel", message=1).claims_done and built.charges() == [300, 200]


def test_an_edit_that_now_reports_a_safety_event_is_still_raised():
    built = desk(understood(charge()), understood(request("safety_event", "escalate", priority="P0")))
    built.say("add 200 towel", update=1)
    assert edit(built, "guest collapsed", message=1).priority == "P0"


def test_the_edit_answer_is_in_the_senders_language():
    built = desk(understood(charge()), understood(charge(amount=300)))
    built.say("200 तौलिया जोड़ो", update=1)
    assert DEVANAGARI.search(edit(built, "300 तौलिया जोड़ो", message=1).text)


def test_the_telegram_adapter_sends_nothing_when_there_is_nothing_to_say():
    class Silent:
        on = frozenset()

        def handle(self, event):
            return None

    built = Desk()
    telegram = Telegram()
    adapter = bot.Adapter(built.conn, Silent(), None, ops_chat=OPS_CHAT, send=telegram.send, now=clock)
    asyncio.run(adapter.on_message(update()))
    assert telegram.sent == []


def test_f4_one_delivery_twice_is_one_charge():
    built = desk(understood(charge(amount=60, reason="padlock charge")))
    built.say(dev_text("F4"), update=5)
    built.say(dev_text("F4"), update=5)
    assert built.charges() == [300, 60]


# --- a room the model put in the wrong field (G6) ----------------------------------------------------------


def moved(**entities):
    wanted = request("bed_move", "act", ["move_bed"], booking_id="GS12345", **entities)
    built = desk(understood(wanted))
    return built, built.say("move GS12345")


def test_a_destination_given_as_just_room_is_still_judged_by_the_rules():
    """G6: bed 4 of room 201, a dorm for the other gender, was read as bed 4 of the guest's own room."""
    built, reply = moved(room="201", to_bed=4)
    assert (reply.decision, reply.tier) == ("escalate", "T3") and untouched(built)


@pytest.mark.parametrize("to_bed", [1, 7])
def test_a_room_that_may_or_may_not_be_the_destination_is_asked_about_never_guessed(to_bed):
    built, reply = moved(room="104", to_bed=to_bed)
    assert (reply.decision, reply.asked) == ("ask", "to_bed") and untouched(built)


def test_naming_the_guests_own_room_moves_within_it():
    built, reply = moved(room="203", to_bed=7)
    assert reply.claims_done


def test_a_room_used_to_find_the_guest_is_not_taken_as_the_destination():
    wanted = request("bed_move", "act", ["move_bed"], guest_name="Karan M.", room="203", to_bed=7)
    assert desk(understood(wanted)).say("move Karan").claims_done
