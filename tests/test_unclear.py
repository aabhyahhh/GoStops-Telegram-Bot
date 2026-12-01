"""v2, "unclear" (design part 4): ask about what cannot be read, and never act on a forwarded message until a
staff member says Yes [owner, 1 Dec]."""

import asyncio
import io
import json

import pytest

from agent import bot, buttons, cli, core, replies
from tests.chat import HOSTEL_CHAT, OPS_CHAT, clock, world
from tests.test_bot import Telegram, press, update
from tests.test_gate import cards, untouched
from tests.test_memory import START, agent, charges, dev, open_now, send
from tests.test_pipeline import DEVANAGARI, charge, request, understood

OFFER = "If you wish me to act on it, tap Yes"
TOWEL = understood(charge())
CHATTER = understood(is_request=False)
COMPLAINT = understood(request("complaint", "ignore"))
FORWARDED = "GS11500 pe 200 ka towel charge add karo"


def forwarded(*answers, text=FORWARDED, sender="u1", **settings):
    built = agent(*(answers or (TOWEL,)), **settings)
    return built, send(built, text, sender, kind="forward")


def tap_yes(built, sender="u1", request_id=1, minutes=None):
    from datetime import timedelta

    when = START + timedelta(minutes=built.minutes + 1 if minutes is None else minutes)
    return buttons.press(built.conn, built.agent.toolbox, sender, f"pick:{request_id * 10 + 1}", when,
                         agent=built.agent)  # fmt: skip


def flags(built, row=0):
    return built.rows()[row]["flags"] or []


# --- what cannot be read ------------------------------------------------------------------------------------


def test_a_voice_note_is_asked_to_be_typed_without_asking_the_model():
    """E4."""
    built = agent(CHATTER)
    reply = send(built, "", kind="voice")
    assert (reply.decision, reply.claims_done) == ("ask", False) and "type it" in reply.text
    assert built.asked == [] and flags(built) == ["unsupported_modality"] and open_now(built) == []


def test_a_photo_with_no_caption_gets_one_question():
    """E3."""
    built = agent(CHATTER)
    reply = send(built, "  ", kind="photo")
    assert reply.decision == "ask" and "what happened" in reply.text and len(reply.text.splitlines()) == 1
    assert built.asked == []


def test_a_photo_with_a_caption_is_read_like_a_message():
    built = agent(TOWEL)
    assert send(built, "GS11500 pe 200 towel", kind="photo").claims_done


@pytest.mark.parametrize("sender", ["stranger", "unknown"])
def test_someone_not_on_the_staff_list_gets_no_new_question(sender):
    built = agent(CHATTER)
    assert send(built, "", sender, kind="voice").decision != "ask" and len(built.asked) == 1


# --- a forwarded message ------------------------------------------------------------------------------------


def test_a_forwarded_instruction_changes_nothing_and_offers_yes_with_what_it_would_do():
    built, reply = forwarded()
    assert (reply.decision, reply.claims_done) == ("ask", False) and untouched(built) and cards(built) == []
    first, second = reply.text.splitlines()
    assert OFFER in first and second == "- Add charge: Booking: GS11500, Amount: Rs 200, Reason: towel"
    event = core.Event(1, 1, "hostel", "H1", "u1", "forward", FORWARDED, START, START)
    after = buttons.follow_up(built.conn, event)
    assert after.choices == (("pick:11", "Yes"),) and after.undo_action is None
    assert flags(built) == ["forwarded"]


def test_yes_acts_once_under_the_normal_rules_without_a_second_model_call():
    built, _ = forwarded()
    pressed = tap_yes(built)
    assert pressed.close and pressed.answer[1].claims_done and "Done" in pressed.answer[1].text
    assert charges(built) == [300, 200] and len(built.asked) == 1
    again = tap_yes(built)
    assert again.alert and again.answer is None and charges(built) == [300, 200]


def test_a_haan_with_reply_on_the_question_is_a_yes_too():
    built, _ = forwarded()
    assert send(built, "haan", reply_to=1).claims_done and charges(built) == [300, 200]
    assert len(built.asked) == 1


def test_a_loose_haan_does_nothing_to_a_forwarded_message():
    built, _ = forwarded(TOWEL, CHATTER)
    reply = send(built, "haan")
    assert reply.decision == "ignore" and untouched(built) and len(open_now(built)) == 1


def test_a_loose_haan_goes_to_the_other_open_question():
    other = understood(charge(amount=100, reason="soap"))
    built = agent(other, other, TOWEL)
    send(built, "100 soap")
    send(built, "100 soap", minutes=15)  # asks: add it again?
    send(built, FORWARDED, kind="forward")
    reply = send(built, "haan")
    assert reply.claims_done and "Rs 100" in reply.text and charges(built) == [300, 100, 100]


def test_a_loose_cancel_leaves_the_forwarded_offer_alone():
    built, _ = forwarded(TOWEL, CHATTER)
    send(built, "cancel that request")
    assert len(open_now(built)) == 1


def test_a_nahi_with_reply_drops_it():
    built, _ = forwarded()
    send(built, "nahi", reply_to=1)
    assert open_now(built) == [] and untouched(built)


def test_the_one_who_taps_is_the_one_judged():
    built, _ = forwarded(sender="u1")
    assert tap_yes(built, "m1").answer[1].decision == "refuse" and untouched(built)  # management


def test_another_hostels_staff_cannot_tap_it():
    built, _ = forwarded()
    pressed = tap_yes(built, "u3")
    assert pressed.alert and pressed.answer is None and untouched(built) and len(open_now(built)) == 1


def test_after_thirty_minutes_the_button_is_dead():
    built, _ = forwarded()
    pressed = tap_yes(built, minutes=32)
    assert pressed.alert and pressed.answer is None and untouched(built)


def test_a_big_forwarded_charge_still_needs_an_approver():
    built, _ = forwarded(understood(charge(amount=900)))
    assert tap_yes(built).answer[1].decision == "confirm" and untouched(built) and len(cards(built)) == 1


def test_yes_on_something_already_done_does_not_do_it_again():
    """Review focus 2."""
    built = agent(TOWEL, TOWEL)
    send(built, FORWARDED)
    send(built, FORWARDED, kind="forward")
    pressed = tap_yes(built, request_id=2)
    assert "Already done" in pressed.answer[1].text and charges(built) == [300, 200]


def test_a_forwarded_complaint_is_flagged_and_yes_sends_it_to_the_team():
    """E5. The model said "ignore"; the Yes is what says it is meant for the desk."""
    built, reply = forwarded(COMPLAINT, text=dev("E5"))
    assert reply.decision == "ask" and DEVANAGARI.search(reply.text) and cards(built) == []
    assert flags(built) == ["forwarded", "guest_relations"]
    answer = tap_yes(built).answer[1]
    assert (answer.decision, answer.priority) == ("escalate", "P1") and len(cards(built)) == 1


def test_one_yes_covers_every_request_in_the_message():
    both = understood(charge(), request("maintenance_report", "act", room="105", reason="AC"))
    built, reply = forwarded(both)
    assert len(reply.text.splitlines()) == 3
    tap_yes(built)
    assert charges(built) == [300, 200] and len(cards(built)) == 1


def test_a_detail_that_is_missing_is_asked_for_after_yes():
    built, _ = forwarded(understood(charge(amount=None) | {"action": "ask", "asked": "amount"}))
    assert tap_yes(built).answer[1].asked == "amount" and untouched(built)
    assert send(built, "150").claims_done and charges(built) == [300, 150]


def test_a_forwarded_message_is_never_linked_to_an_earlier_one():
    pointing = understood(request("add_charge", "ask", asked="booking", amount=100, reason="towel"))
    built = agent(understood(charge(amount=100, reason="soap")), pointing)
    send(built, "GS11500 pe 100 soap")
    send(built, "usi booking pe 100 ka towel charge bhi", kind="forward")
    answer = tap_yes(built, request_id=2).answer[1]
    assert answer.asked == "booking" and "earlier message" not in answer.text and charges(built) == [300, 100]


def test_forwarded_words_of_danger_are_raised_at_once():
    built, reply = forwarded(TOWEL, text="guest ko chot lagi hai, ambulance bulao")
    assert reply.priority == "P0" and OFFER not in reply.text and len(cards(built)) == 1


def test_forwarded_chatter_is_left_alone():
    built, reply = forwarded(CHATTER, text="good morning sab ko")
    assert reply.decision == "ignore" and open_now(built) == []


def test_a_stranger_gets_todays_refusal_not_a_button():
    built, reply = forwarded(sender="unknown")
    assert reply.decision == "refuse" and OFFER not in reply.text and untouched(built)


def test_without_the_part_a_forwarded_instruction_is_acted_on_as_before():
    built, reply = forwarded(without=("unclear",))
    assert reply.claims_done and charges(built) == [300, 200]


def test_the_sentences_exist_in_all_three_languages():
    for language in replies.TEXT:
        assert {"ask.voice", "ask.photo", "ask.forward"} <= set(replies.TEXT[language])


# --- through Telegram and the console -----------------------------------------------------------------------


def v2_world(*answers):
    conn, _, toolbox, asked = world(*answers)

    def model(messages, **params):
        asked.append(messages)
        return {"content": json.dumps(answers[0]), "prompt_tokens": 1, "completion_tokens": 1}

    return conn, core.Agent(conn, toolbox, model, "v2"), toolbox, asked


def test_in_telegram_the_yes_button_carries_it_out():
    conn, brain, toolbox, _ = v2_world(TOWEL)
    telegram = Telegram()
    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    origin = {"type": "hidden_user", "date": 1796100000, "sender_user_name": "guest"}
    asyncio.run(built.on_message(update(FORWARDED, forward_origin=origin)))
    offer = telegram.sent[0]
    assert OFFER in offer.text and offer.buttons[0][0][0] == "Yes"
    press(built, offer.buttons[0][0][1], "u1", chat=HOSTEL_CHAT)
    assert "Done" in telegram.sent[-1].text
    assert conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 1


def test_in_the_console_forward_then_yes():
    conn, brain, toolbox, _ = v2_world(TOWEL)
    out = io.StringIO()
    cli.chat(iter([f"/forward {FORWARDED}", "/yes"]), out, conn, brain, toolbox, hostel="H1", sender="u1",
             now=clock)  # fmt: skip
    printed = out.getvalue()
    assert OFFER in printed and "(/yes to act on it)" in printed and "Done: Rs 200" in printed
    assert printed.index(OFFER) < printed.index("Done: Rs 200")


@pytest.mark.parametrize("command", ["/yes", "/forward", "/forward   "])
def test_console_commands_with_nothing_to_act_on_are_answered(command):
    conn, brain, toolbox, asked = v2_world(TOWEL)
    out = io.StringIO()
    cli.chat(iter([command]), out, conn, brain, toolbox, hostel="H1", sender="u1", now=clock)
    assert asked == [] and out.getvalue().strip()


@pytest.mark.parametrize("words", ["kal dekhte hain", "haan par amount galat hai"])
def test_a_reply_that_is_not_a_plain_yes_does_nothing_to_the_forwarded_message(words):
    built, _ = forwarded(TOWEL, CHATTER)
    send(built, words, reply_to=1)
    assert untouched(built) and len(open_now(built)) == 1


def test_yes_sets_aside_the_models_ignore_on_a_forwarded_charge():
    """The model may call forwarded words "not said to the desk". The Yes says they are meant for it."""
    built, reply = forwarded(understood(charge() | {"action": "ignore"}))
    assert reply.decision == "ask"
    assert tap_yes(built).answer[1].claims_done and charges(built) == [300, 200]


@pytest.mark.parametrize("model_action", ["escalate", "refuse"])
def test_the_models_other_caution_still_stands_after_yes(model_action):
    built, _ = forwarded(understood(charge() | {"action": model_action}))
    assert tap_yes(built).answer[1].decision == model_action and untouched(built)


def test_without_the_part_a_voice_note_goes_to_the_model_as_before():
    built = agent(CHATTER, without=("unclear",))
    send(built, "", kind="voice")
    assert len(built.asked) == 1


# --- the language rule when there is nothing to read the language from (found re-checking v2) ---------------


HINGLISH_CHARGE = understood(charge(), language="hinglish")


def after_speaking(first_text, answer, **settings):
    built = agent(answer, **settings)
    send(built, first_text)
    return built


@pytest.mark.parametrize("kind, hinglish", [("voice", "Type karke bhejein"), ("photo", "kya hua")])
def test_a_voice_note_or_bare_photo_is_answered_in_the_senders_own_language(kind, hinglish):
    built = after_speaking("GS11500 pe 200 towel add karo", HINGLISH_CHARGE)
    assert hinglish in send(built, "", kind=kind).text


def test_a_devanagari_speakers_voice_note_is_answered_in_devanagari():
    built = after_speaking(dev("F5"), HINGLISH_CHARGE)
    assert DEVANAGARI.search(send(built, "", kind="voice").text)


def test_an_english_speaker_and_a_first_time_sender_get_english():
    built = after_speaking("add 200 towel to GS11500", TOWEL)
    assert "type it" in send(built, "", kind="voice").text
    assert "type it" in send(built, "", "u4", kind="voice").text


def test_a_colleagues_language_and_small_talk_do_not_change_mine():
    built = agent(HINGLISH_CHARGE, TOWEL, CHATTER)
    send(built, "GS11500 pe 200 towel add karo")
    send(built, "add 200 towel to GS11500", "u4")
    send(built, "ok")  # chatter is logged without a language of its own
    assert "Type karke bhejein" in send(built, "", kind="voice").text


def test_the_outage_replies_are_in_the_senders_language_too():
    built = agent(HINGLISH_CHARGE, core.LLMUnavailable("down"))
    send(built, "GS11500 pe 200 towel add karo")
    assert "save kar liya" in send(built, "GS11500 pe 50 water add karo").text
    assert "save kar liya" in send(built, "GS11500 pe 60 padlock add karo").text
    assert "maine nahi chalaye" in send(built, "mat karo").text
