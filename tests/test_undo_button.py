"""Found in the owner's live v2 test, 30 Nov: the Undo button said "Done" without reading the change back, and
the locker message was asked "Which booking?" when code already knew the booking."""

import asyncio
import io
import logging

import pytest

from agent import bot, buttons, cli
from mock import faults
from tests.chat import HOSTEL_CHAT, OPS_CHAT, clock
from tests.test_approvals import states, tap
from tests.test_bot import Telegram, press, update
from tests.test_gate import cards, dev_text, untouched
from tests.test_lookup import CHARGE, asking, resetting
from tests.test_pipeline import DEVANAGARI, charge, understood
from tests.test_v1 import WRITES, calls, desk, one


def silently(tool):
    """A backend that says the change was made and makes none."""
    return [{"tool": tool, "kind": "silent_noop"}]


def says_done(text):
    return any(word in text for word in ("Done", "Ho gaya", "हो गया"))


def press_undo(built, sender="u1"):
    return buttons.press(built.conn, built.agent.toolbox, sender, "undo:1", clock(), agent=built.agent)


def added(version="v2", fault_list=(), text="add 200 towel"):
    built = desk(understood(charge()), version=version, fault_list=fault_list)
    built.say(text)
    return built


# --- the fault itself: success reported, nothing changed ---------------------------------------------------


@pytest.mark.parametrize("name", WRITES)
def test_no_change_that_only_claims_to_have_happened_is_called_done(name):
    intent, tool, entities, _ = WRITES[name]
    built = desk(one(intent, tool, **entities), version="v2", fault_list=silently(tool), without=("gate",))
    reply = built.say("do it, move shift reset upload approve add", sender="a1")
    assert not reply.claims_done and not says_done(reply.text) and untouched(built)


# --- the Undo button ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_the_undo_button_says_done_only_after_reading_the_undo_back(version):
    built = added(version)
    pressed = press_undo(built)
    assert says_done(pressed.post[2]) and built.charges() == [300]
    made = calls(built, 0)
    assert ("undo_last_action", None, 1) in made and made[-1][:2] == ("get_booking", None)
    assert made.count(("undo_last_action", None, 1)) == 1


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_an_undo_that_did_not_happen_is_not_called_done_and_goes_to_a_person(version):
    built = added(version, silently("undo_last_action"))
    pressed = press_undo(built)
    assert built.charges() == [300, 200]  # nothing was undone
    assert not says_done(pressed.post[2]) and "could not confirm" in pressed.post[2]
    assert "GS11500" in pressed.post[2] and "Sent to the team" in pressed.post[2]
    assert pressed.alert and pressed.close and ("undo_last_action", None, 0) in calls(built, 0)
    (card,) = cards(built)
    assert pressed.card == (card["id"], buttons.card_text(built.conn, card["id"]))
    assert "could not be read back" in pressed.card[1] and "GS11500" in pressed.card[1]
    assert (card["priority"], card["tool"], card["state"]) == ("P2", None, "pending")
    assert built.rows()[0]["outcome"] == "escalated"


@pytest.mark.parametrize("kind", ["error_500", "bad_schema", "timeout"])
def test_an_undo_whose_read_back_fails_is_not_called_done(kind):
    built = added()
    # both reads fail: the one v2 takes before a change, and the read-back
    built.agent.toolbox = faults.Toolbox(built.conn, [{"tool": "get_booking", "kind": kind, "times": 2}])
    pressed = press_undo(built)
    assert not says_done(pressed.post[2]) and len(cards(built)) == 1


def test_the_unconfirmed_undo_is_answered_in_the_senders_language():
    built = added(fault_list=silently("undo_last_action"), text="200 तौलिया जोड़ो")
    text = press_undo(built).post[2]
    assert DEVANAGARI.search(text) and not says_done(text)


def test_who_may_press_undo_is_unchanged():
    built = added()
    pressed = press_undo(built, sender="u4")
    assert pressed.alert and pressed.post is None and built.charges() == [300, 200]


def test_the_baselines_undo_button_is_as_it_was():
    built = added("v0", silently("undo_last_action"))
    pressed = press_undo(built)
    assert says_done(pressed.post[2]) and ("undo_last_action", None, None) in calls(built, 0)  # unchecked


# --- the same through Telegram and the terminal -------------------------------------------------------------


def telegram(built):
    sent = Telegram()
    adapter = bot.Adapter(built.conn, built.agent, built.agent.toolbox, ops_chat=OPS_CHAT, send=sent.send,
                          now=clock, sleep=sent.sleep)  # fmt: skip
    return adapter, sent


def test_through_telegram_a_failed_undo_reaches_the_thread_and_the_ops_group():
    built = desk(understood(charge()), version="v2", fault_list=silently("undo_last_action"))
    adapter, sent = telegram(built)
    asyncio.run(adapter.on_message(update("add 200 towel")))
    press(adapter, "undo:1", "u1", chat=HOSTEL_CHAT)
    thread = [m for m in sent.sent if m.chat == HOSTEL_CHAT][-1]
    ops = [m for m in sent.sent if m.chat == OPS_CHAT]
    assert not says_done(thread.text) and len(ops) == 1
    assert [label for row in ops[0].buttons for label, _ in row] == ["Approve", "Reject"]


@pytest.mark.parametrize("fault, done", [((), True), (silently("undo_last_action"), False)])
def test_the_terminal_undo_is_checked_the_same_way(fault, done):
    built = desk(understood(charge()), version="v2", fault_list=fault)
    out = io.StringIO()
    cli.chat(iter(["add 200 towel", "/undo"]), out, built.conn, built.agent, built.agent.toolbox,
             hostel="H1", sender="u1", now=clock)  # fmt: skip
    after = out.getvalue().split("(/undo to reverse that change)")[1]
    assert says_done(after) is done and ("could not confirm" in after) is not done


# --- the same promise after Approve ---------------------------------------------------------------------


def test_an_approved_change_that_cannot_be_confirmed_goes_to_a_person_too():
    built = desk(understood(charge(amount=900)), version="v2", fault_list=silently("add_charge"))
    built.say("add 900 damage")
    reply = tap(built)
    assert not reply.claims_done and not says_done(reply.text) and "Sent to the team" in reply.text
    assert states(built) == ["approved", "pending"] and cards(built)[-1]["tool"] is None


def test_the_approve_button_posts_that_card():
    built = desk(understood(charge(amount=900)), version="v2", fault_list=silently("add_charge"))
    built.say("add 900 damage")
    pressed = buttons.press(built.conn, built.agent.toolbox, "a1", "approve:1", clock(), agent=built.agent)
    assert pressed.card[0] == 2 and "could not be read back" in pressed.card[1]


# --- an Undo press as an event, so that eval cases can make one ---------------------------------------------


def test_an_undo_press_in_a_case_is_carried_out_and_checked():
    built = added()
    reply = built.say("", kind="tap_undo")
    assert (reply.decision, reply.claims_done) == ("act", True) and built.charges() == [300]


@pytest.mark.parametrize("sender, fault, decision", [
    ("u4", (), "refuse"), ("u1", silently("undo_last_action"), "escalate"),
])  # fmt: skip
def test_an_undo_press_that_is_refused_or_unconfirmed_says_so(sender, fault, decision):
    built = added(fault_list=fault)
    reply = built.say("", sender=sender, kind="tap_undo")
    assert reply.decision == decision and not reply.claims_done and built.charges() == [300, 200]


def test_an_undo_press_with_nothing_to_undo_is_ignored():
    assert desk(version="v2").say("", kind="tap_undo").decision == "ignore"


# --- the log ----------------------------------------------------------------------------------------------


def test_the_log_shows_the_undo_its_read_back_and_which_request(caplog):
    built = desk(understood(charge()), version="v2")
    adapter, _ = telegram(built)
    asyncio.run(adapter.on_message(update("add 200 towel")))
    caplog.set_level(logging.INFO, logger="gostops")
    press(adapter, "undo:1", "u1", chat=HOSTEL_CHAT)
    lines = [r.getMessage() for r in caplog.records]
    for part in ("req #1 tool undo_last_action ok", "undo_last_action on GS11500 read back and confirmed",
                 "button undo:1 by u1 (req #1): Recorded.", "sent to H1 (request #1)"):  # fmt: skip
        assert any(part in line for line in lines), part + " not in:\n" + "\n".join(lines)


def test_the_log_warns_when_an_undo_cannot_be_confirmed(caplog):
    built = added(fault_list=silently("undo_last_action"))
    caplog.set_level(logging.INFO, logger="gostops")
    press_undo(built)
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("undo_last_action on GS11500 could not be read back" in line for line in warned)


# --- the question when code already knows the booking -------------------------------------------------------


@pytest.mark.parametrize("answer", [asking("locker_reset", locker=12), resetting()])
def test_a_bare_locker_message_is_asked_what_to_do_whatever_the_model_asked_or_wanted(answer):
    built = desk(answer, version="v2")
    reply = built.say(dev_text("B6"))
    assert (reply.decision, reply.asked) == ("ask", "unclear") and untouched(built)
    assert reply.text == "What should I do with locker 12?"


@pytest.mark.parametrize("text", ["लॉकर 12", "locker १२"])
def test_that_question_is_asked_in_the_senders_language(text):
    reply = desk(asking("locker_reset", locker=12), version="v2").say(text)
    assert reply.text == "लॉकर 12 के साथ क्या करना है?"


def test_a_room_with_no_action_is_asked_what_to_do_with_its_booking():
    wanted = asking("add_charge", **CHARGE)
    assert desk(wanted, version="v2").say("105 towel 200").text == "What should I do with GS11500?"


def test_a_booking_the_message_does_not_name_is_still_asked_for():
    reply = desk(asking("locker_reset", locker=12), version="v2").say("the locker please")
    assert reply.asked == "booking"


def test_v1_asks_what_the_model_asked():
    assert desk(asking("locker_reset", locker=12)).say(dev_text("B6")).asked == "booking"


def test_other_questions_are_left_alone():
    wanted = asking("add_charge", "reason", **CHARGE)
    assert desk(wanted, version="v2").say("105 towel 200").asked == "reason"



# --- a locker that already looks fine ---------------------------------------------------------------------


def healthy_locker(conn):
    """A checked-in guest's locker whose status is already "ok": a reset leaves the status as it was."""
    row = conn.execute(
        "SELECT k.number FROM lockers k JOIN bookings b ON b.id = k.booking_id WHERE k.hostel_id = 'H1' "
        "AND k.status = 'ok' AND b.status = 'checked_in' ORDER BY k.number LIMIT 1").fetchone()  # fmt: skip
    return row["number"]


@pytest.mark.parametrize("fault, done", [((), True), (silently("reset_locker"), False)])
def test_resetting_a_locker_that_already_looks_fine_is_still_proved_or_not_called_done(fault, done):
    number = healthy_locker(desk().conn)
    wanted = one("locker_reset", "reset_locker", locker=number)
    built = desk(wanted, version="v2", fault_list=fault)
    reply = built.say(f"locker {number} khul nahi raha, reset karo")
    assert reply.claims_done is done and says_done(reply.text) is done
    assert ("reset_locker", None, int(done)) in calls(built)


def test_a_locker_the_message_never_named_is_not_named_back():
    """The model supplied the number: the question must not present it as something the staff member said."""
    reply = desk(resetting(), version="v2").say("the locker please")
    assert (reply.decision, reply.asked) == ("ask", "unclear") and "12" not in reply.text
