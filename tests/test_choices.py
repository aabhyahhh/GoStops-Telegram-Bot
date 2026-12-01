"""Issue 4 and D36: when the agent knows the choices it lists them; one can be typed, replied or tapped."""

import asyncio

import pytest

from agent import bot, buttons, memory, replies, tools
from tests.chat import HOSTEL_CHAT, IDS, OPS_CHAT, clock
from tests.test_bot import Telegram, press, update
from tests.test_gate import cards, dev_text, untouched
from tests.test_memory import agent, charges, open_now, send
from tests.test_pipeline import DEVANAGARI, charge, request, understood
from tests.test_v1 import desk

UNDO = understood(request("undo", "act", ["undo_last_action"]))


def two_changes(second_booking="GS11400", *then):
    built = agent(understood(charge(amount=100, reason="soap")),
                  understood(charge(booking_id=second_booking, amount=150, reason="towel")), UNDO, *then)
    send(built, "100 soap")
    send(built, "150 towel")
    reply = send(built, "undo karo")
    assert reply.asked == "which_request"
    return built, reply


def bill(built):
    return {b: [c.amount for c in tools.get_booking(built.conn, "H1", b).charges]
            for b in ("GS11500", "GS11400")}  # fmt: skip


SOAP_GONE = {"GS11500": [300], "GS11400": [150]}
TOWEL_GONE = {"GS11500": [300, 100], "GS11400": []}


# --- which change -----------------------------------------------------------------------------------------


def test_which_one_lists_the_changes_that_could_be_undone():
    _, reply = two_changes()
    assert reply.text.splitlines()[1:] == ["1) Rs 100 soap, GS11500", "2) Rs 150 towel, GS11400"]


@pytest.mark.parametrize("answer, left", [
    ("1", SOAP_GONE), ("2", TOWEL_GONE), ("GS11400", TOWEL_GONE), ("soap", SOAP_GONE), ("150", TOWEL_GONE),
    ("soap wala", SOAP_GONE), ("GS11500 ka", SOAP_GONE),
])  # fmt: skip
def test_a_number_or_a_detail_that_fits_one_choice_undoes_exactly_that_one(answer, left):
    built, _ = two_changes()
    reply = send(built, answer)
    assert reply.claims_done and bill(built) == left and len(built.asked) == 3  # no model call for it


def test_two_changes_on_one_booking_can_be_told_apart():
    built, _ = two_changes("GS11500")
    reply = send(built, "1")
    assert reply.claims_done and bill(built)["GS11500"] == [300, 150]  # the older one
    assert reply.text == "Done: that change on GS11500 is undone."  # it was not the last one


@pytest.mark.parametrize("language, text", [
    ("english", "Done: that change on GS11500 is undone."),
    ("hinglish", "Ho gaya: GS11500 ka woh badlav wapas kar diya."),
    ("deva", "हो गया: GS11500 का वह बदलाव वापस किया।"),
])  # fmt: skip
def test_an_undo_never_calls_the_change_the_last_one(language, text):
    """Any change can be picked from the list, or undone by its own button, so it may not be the latest."""
    assert replies.say(language, "done.undo_last_action", booking="GS11500") == text


@pytest.mark.parametrize("answer", ["GS11500", "3", "0", "pehle wala nahi, doosra"])
def test_what_fits_no_single_choice_undoes_nothing(answer):
    built, _ = two_changes("GS11500", understood())
    send(built, answer)
    assert bill(built)["GS11500"] == [300, 100, 150]


def test_a_colleagues_list_number_needs_reply_and_then_the_rules_still_apply():
    built, _ = two_changes("GS11400", understood())
    assert send(built, "1", "u4").decision == "ignore" and len(open_now(built)) == 1
    asked_in = open_now(built)[0].data["ids"][0]
    assert send(built, "1", "u4", reply_to=asked_in).decision == "refuse"  # not their change to undo
    assert bill(built) == {"GS11500": [300, 100], "GS11400": [150]}


# --- which booking, which bed ------------------------------------------------------------------------------


def several(room="101"):
    return agent(understood(request("id_upload_issue", "ask", asked="booking", room=room)), understood())


def test_two_to_four_bookings_that_fit_are_listed_and_a_number_picks_one():
    built = agent(understood(request("charge_explain", "ask", asked="booking", guest_name="Rahul")))
    reply = send(built, "Rahul ka charge")
    listed = reply.text.splitlines()[1:]
    assert 2 <= len(listed) <= 4 and all(line[0].isdigit() and "Rahul" in line for line in listed)
    second = listed[1].split()[1]
    send(built, "2")
    assert second in built.rows()[-1]["raw_text"] or built.rows()[-1]["entities"]["booking_id"] == second


def test_more_than_four_are_not_listed():
    reply = send(several("301"), "301 upload fail")
    assert len(reply.text.splitlines()) == 1


def move_to_a_taken_bed():
    """Room 102 has three free beds; bed 1 there is taken. It is another dorm type than GS12345's."""
    wanted = request("bed_move", "act", ["move_bed"], booking_id="GS12345", to_room="102", to_bed=1)
    built = agent(understood(wanted), understood())
    reply = send(built, "GS12345 ko room 102 bed 1 pe shift karo")
    return built, reply


def free_beds(built, room="H1-102"):
    """A guest who has checked out holds no bed, whatever the old record says."""
    return [r["number"] for r in built.conn.execute(
        "SELECT d.number FROM beds d WHERE d.room_id = ? AND d.id NOT IN (SELECT bb.bed_id FROM booking_beds "
        "bb JOIN bookings b ON b.id = bb.booking_id WHERE b.status NOT IN ('checked_out', 'cancelled')) "
        "ORDER BY d.number", (room,))]  # fmt: skip


def test_a_taken_bed_lists_the_free_ones_by_their_bed_numbers():
    built, reply = move_to_a_taken_bed()
    free = free_beds(built)
    assert reply.asked == "bed_unavailable" and 2 <= len(free) <= 4
    assert reply.text.splitlines()[1:] == [f"• room 102 bed {n}" for n in free]


def test_a_number_after_that_list_means_the_bed_not_the_place_in_the_list_and_still_needs_approval():
    built, _ = move_to_a_taken_bed()
    wanted = free_beds(built)[-1]
    reply = send(built, str(wanted))
    assert reply.decision == "confirm" and untouched(built)
    assert cards(built)[0]["snapshot"]["plan"]["args"]["to_bed"] == f"H1-102-{wanted}"


def test_more_than_four_free_beds_are_not_listed():
    wanted = request("bed_move", "act", ["move_bed"], booking_id="GS12345", to_bed=5)
    reply = send(agent(understood(wanted)), "GS12345 ko bed 5 pe shift karo")  # room 203 has six free
    assert reply.asked == "bed_unavailable" and len(reply.text.splitlines()) == 1


def test_the_list_speaks_the_senders_language():
    wanted = request("bed_move", "act", booking_id="GS12345", to_room="102", to_bed=1)
    reply = send(agent(understood(wanted)), "GS12345 को कमरा 102 के बेड 1 पर शिफ्ट करो")
    assert DEVANAGARI.search(reply.text.splitlines()[-1])


def test_v1_lists_nothing():
    built = desk(understood(charge(amount=100, reason="soap")), understood(charge(amount=150)), UNDO)
    send(built, "100 soap")
    send(built, "150 towel")
    assert len(send(built, "undo karo").text.splitlines()) == 1


def test_the_card_is_unchanged_by_the_new_facts():
    built = agent(understood(charge(amount=900)))
    send(built, "add 900")
    assert len(cards(built)) == 1 and untouched(built) and dev_text("A1")


# --- on Telegram ------------------------------------------------------------------------------------------


def chat(*answers):
    built = agent(*answers)
    telegram = Telegram()
    adapter = bot.Adapter(built.conn, built.agent, built.agent.toolbox, ops_chat=OPS_CHAT, send=telegram.send,
                          now=clock, sleep=telegram.sleep)  # fmt: skip
    return built, adapter, telegram


def say(adapter, text, n, sender="u1", reply_to=None):
    extra = {}
    if reply_to:
        extra["reply_to_message"] = {"message_id": reply_to, "date": 1796100000,
                                     "chat": {"id": HOSTEL_CHAT, "type": "group"}}  # fmt: skip
    asyncio.run(adapter.on_message(update(text, update_id=n, message_id=100 + n, sender=sender, **extra)))


def undo_question():
    soap = understood(charge(amount=100, reason="soap"))
    towel = understood(charge(booking_id="GS11400", amount=150, reason="towel"))
    built, adapter, telegram = chat(soap, towel, UNDO, understood())
    for n, text in enumerate(("100 soap", "150 towel", "undo karo"), start=1):
        say(adapter, text, n)
    return built, adapter, telegram, telegram.sent[-1]


def pick_buttons(message):
    return [(label, data) for row in message.buttons for label, data in row if data.startswith("pick:")]


def test_each_choice_has_its_button():
    *_, question = undo_question()
    assert [label for label, _ in pick_buttons(question)] == ["1) Rs 100 soap, GS11500",
                                                             "2) Rs 150 towel, GS11400"]  # fmt: skip


def test_tapping_a_choice_carries_it_out_and_answers_in_the_thread_with_its_buttons():
    built, adapter, telegram, question = undo_question()
    answered = press(adapter, pick_buttons(question)[1][1], "u1", chat=HOSTEL_CHAT)
    assert "buttons removed" in answered and bill(built) == TOWEL_GONE
    last = telegram.sent[-1]
    assert last.chat == HOSTEL_CHAT and last.reply_to == 103 and "GS11400" in last.text
    assert ("👍" in [label for row in last.buttons for label, _ in row])


def test_a_second_tap_does_nothing():
    built, adapter, telegram, question = undo_question()
    data = pick_buttons(question)[1][1]
    press(adapter, data, "u1", chat=HOSTEL_CHAT)
    sent = len(telegram.sent)
    again = press(adapter, data, "u1", chat=HOSTEL_CHAT)
    assert again == [("That button no longer points to anything.", True)]
    assert len(telegram.sent) == sent and bill(built) == TOWEL_GONE


def test_a_tap_after_the_question_expired_does_nothing():
    built, adapter, telegram, question = undo_question()
    later = clock().replace(hour=clock().hour + 1)
    adapter.now = lambda: later
    answered = press(adapter, pick_buttons(question)[0][1], "u1", chat=HOSTEL_CHAT)
    assert answered[0][1] is True and bill(built) == {"GS11500": [300, 100], "GS11400": [150]}


@pytest.mark.parametrize("sender", ["stranger", "u2"])
def test_a_tap_from_outside_the_hostel_does_nothing(sender):
    IDS.setdefault("u2", 1002)
    built, adapter, telegram, question = undo_question()
    answered = press(adapter, pick_buttons(question)[0][1], sender, chat=HOSTEL_CHAT)
    assert answered[0][1] is True and bill(built)["GS11500"] == [300, 100]
    assert len(memory.open_questions(built.conn, "H1", HOSTEL_CHAT, clock())) == 1


def test_a_tap_obeys_the_same_rules_as_typing():
    built, adapter, telegram, question = undo_question()
    press(adapter, pick_buttons(question)[0][1], "u4", chat=HOSTEL_CHAT)  # u4 did not make that change
    assert bill(built)["GS11500"] == [300, 100] and "Only the person" in telegram.sent[-1].text


def test_a_made_up_choice_number_is_not_accepted():
    built, adapter, telegram, question = undo_question()
    data = pick_buttons(question)[0][1]
    ref = int(data.split(":")[1].split("@")[0])
    forged = f"pick:{ref // 10 * 10 + 9}@{adapter.session}"
    assert press(adapter, forged, "u1", chat=HOSTEL_CHAT)[0][1] is True


def test_replying_to_the_bots_question_lets_a_colleagues_bare_number_count():
    asking = request("add_charge", "ask", asked="amount", booking_id="GS11500", reason="x")
    built, adapter, telegram = chat(understood(asking), understood())
    say(adapter, "add a charge", 1)
    question_id = telegram.sent[-1].message_id
    say(adapter, "150", 2, sender="u4")
    assert charges(built) == [300]
    say(adapter, "150", 3, sender="u4", reply_to=question_id)
    assert charges(built) == [300, 150]


def test_the_adapter_reads_telegrams_reply():
    _, adapter, _ = chat(understood())
    event = adapter.event_from(update("150", reply_to_message={
        "message_id": 77, "date": 1796100000, "chat": {"id": HOSTEL_CHAT, "type": "group"}}))
    assert event.reply_to == 77 and adapter.event_from(update("150", update_id=2)).reply_to is None


def test_the_real_sender_returns_the_sent_messages_id():
    class Fake:
        async def send_message(self, **kwargs):
            return type("Sent", (), {"message_id": 4242})()

    assert asyncio.run(bot.telegram_sender(Fake())(OPS_CHAT, "hi")) == 4242


def test_buttons_module_reads_pick_only_with_a_gated_agent():
    built = desk(UNDO, version="v0")
    pressed = buttons.press(built.conn, built.agent.toolbox, "u1", "pick:11", clock(), agent=built.agent)
    assert pressed.alert and untouched(built)
