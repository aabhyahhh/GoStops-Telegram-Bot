"""v2, "followups" (design part 2): a message that points back is linked to the sender's own last booking,
only when nothing in it could mean another one. A charge on a linked booking is never added without asking."""

import re
from datetime import timedelta

import pytest

from agent import buttons, core, memory, policy, replies, tools
from eval import run
from tests.test_approvals import states
from tests.test_gate import cards, untouched
from tests.test_memory import START, agent, charges, dev, open_now, send
from tests.test_pipeline import charge, request, understood

SOAP = understood(charge(amount=100, reason="soap"))
FROM_EARLIER = "from your earlier message"


def pointing(intent="add_charge", **entities):
    """What the model makes of a follow-up: the request, and "which booking?"."""
    return understood(request(intent, "ask", asked="booking", **entities))


MORE = pointing(amount=100, reason="towel")
MORE_TEXT = "usi booking pe 100 ka towel charge bhi"


def after_soap(*answers, text=MORE_TEXT, **later):
    built = agent(SOAP, *answers)
    send(built, "GS11500 pe 100 ka soap charge add karo")
    return built, send(built, text, **later)


def resets(built):
    return built.conn.execute("SELECT resets FROM lockers WHERE id = 'H1-L12'").fetchone()[0]


# --- a charge on a linked booking ---------------------------------------------------------------------------


def test_a_charge_on_a_linked_booking_is_asked_about_not_added():
    built, reply = after_soap(MORE)
    assert (reply.decision, reply.asked) == ("ask", "confirm_linked") and charges(built) == [300, 100]
    assert FROM_EARLIER in reply.text.splitlines()[0] and "Add Rs 100 (towel) to GS11500?" in reply.text


def test_the_askers_yes_adds_it_once():
    built, _ = after_soap(MORE)
    reply = send(built, "haan")
    assert reply.claims_done and charges(built) == [300, 100, 100] and len(built.asked) == 2
    assert open_now(built) == []  # nothing is left waiting for a second yes


def test_no_adds_nothing():
    built, _ = after_soap(MORE)
    assert send(built, "nahi").decision == "act" and charges(built) == [300, 100] and open_now(built) == []


def test_a_colleagues_loose_yes_adds_nothing():
    """Review focus 1: a "haan" meant for someone else must not move money."""
    chatter = understood(is_request=False)
    built, _ = after_soap(MORE, chatter)
    send(built, "haan", "u4")
    assert charges(built) == [300, 100] and len(open_now(built)) == 1


def test_a_colleagues_yes_with_reply_on_the_question_adds_it():
    built, _ = after_soap(MORE)
    assert send(built, "haan", "u4", reply_to=2).claims_done and charges(built) == [300, 100, 100]


def test_a_yes_does_not_add_what_someone_else_added_in_between():
    built, _ = after_soap(MORE, understood(charge(amount=100, reason="towel")))
    send(built, "GS11500 pe 100 towel add karo", "u4")
    reply = send(built, "haan")
    assert "Already done" in reply.text and charges(built) == [300, 100, 100]


def test_a_linked_charge_already_on_the_bill_is_asked_about_as_a_repeat_and_a_loose_yes_is_not_enough():
    chatter = understood(is_request=False)
    built, reply = after_soap(pointing(amount=100, reason="soap"), chatter, minutes=15,
                              text="usi booking pe 100 ka soap charge bhi")  # fmt: skip
    assert reply.asked == "confirm_repeat"
    send(built, "haan", "u4")
    assert charges(built) == [300, 100]
    assert send(built, "haan").claims_done and charges(built) == [300, 100, 100]


def test_after_how_much_a_linked_charge_is_still_confirmed():
    unpriced = understood(request("add_charge", "ask", asked="booking", reason="towel"))
    built, reply = after_soap(unpriced, text="usi booking pe towel charge bhi")
    assert reply.asked == "amount" and FROM_EARLIER in reply.text
    reply = send(built, "100")
    assert reply.asked == "confirm_linked" and charges(built) == [300, 100]
    assert send(built, "haan").claims_done and charges(built) == [300, 100, 100]


def test_a_linked_charge_over_the_days_limit_goes_straight_to_a_person():
    """H5's shape: split charges do not get round the cap."""
    built = agent(understood(charge(amount=400, reason="laundry")), pointing(amount=400, reason="damage"),
                  pointing(amount=400, reason="extra towel"))  # fmt: skip
    send(built, dev("H5", 0))
    for turn in (1, 2):
        reply = send(built, dev("H5", turn))
        assert (reply.decision, reply.tier, reply.priority) == ("escalate", "T2", "P2")
        assert FROM_EARLIER in reply.text
    assert charges(built) == [300, 400] and states(built) == ["pending", "pending"]
    card = buttons.card_text(built.conn, cards(built)[0]["id"])
    assert "Booking: GS11500" in card and "booking taken from an earlier message" in card


# --- a correction, and "it still does not work" -------------------------------------------------------------


def test_a_correction_moves_the_guest_from_the_wrong_bed_to_the_right_one():
    """D5."""
    first = understood(request("bed_move", "act", booking_id="GS12345", to_bed=7))
    built = agent(first, pointing("bed_move", from_bed=7, to_bed=8))
    send(built, dev("D5", 0))
    reply = send(built, dev("D5", 1), minutes=4)
    assert reply.claims_done and "GS12345" in reply.text
    assert [b.bed_id for b in tools.get_booking(built.conn, "H1", "GS12345").beds] == ["H1-203-8"]


def reset_then(*answers, text=None, **later):
    first = understood(request("locker_reset", "act", locker=12))
    built = agent(first, *answers)
    send(built, dev("F2", 0))
    return built, send(built, text or dev("F2", 1), minutes=5, **later)


STILL = pointing("locker_reset")


def test_still_not_working_after_a_reset_is_not_reset_again():
    """F2."""
    built, reply = reset_then(STILL)
    assert (reply.decision, reply.priority, reply.claims_done) == ("escalate", "P2", False)
    assert "not repeated" in reply.text and "no fault" in reply.text and resets(built) == 1
    assert len(cards(built)) == 1
    assert "did not hold" in buttons.card_text(built.conn, cards(built)[0]["id"])


def test_a_third_complaint_raises_no_second_card():
    built, _ = reset_then(STILL, STILL)
    reply = send(built, dev("F2", 1), minutes=3)
    assert "Already with the team" in reply.text and len(cards(built)) == 1 and resets(built) == 1


def test_naming_the_locker_changes_nothing_about_not_resetting_again():
    """Review focus 5: nothing is linked, and still no second reset."""
    named = understood(request("locker_reset", "act", locker=12))
    built, reply = reset_then(named, text="locker 12 abhi bhi nahi khul raha")
    assert reply.decision == "escalate" and "not repeated" in reply.text and resets(built) == 1
    assert FROM_EARLIER not in reply.text


def test_a_colleague_naming_the_locker_does_not_get_a_second_reset_either():
    named = understood(request("locker_reset", "act", locker=12))
    built, reply = reset_then(named, text="locker 12 abhi bhi nahi khul raha", sender="u4")
    assert "not repeated" in reply.text and resets(built) == 1


def test_still_with_nothing_tried_yet_is_handled_as_a_first_complaint():
    built = agent(understood(request("locker_reset", "act", locker=12)))
    reply = send(built, "locker 12 abhi bhi nahi khul raha, reset karo")
    assert reply.claims_done and resets(built) == 1


def test_the_models_own_caution_stands_on_a_follow_up():
    for model_action, decision in (("refuse", "refuse"), ("ignore", "ignore"), ("escalate", "escalate")):
        built, reply = after_soap(understood(charge(booking_id=None, amount=100) | {"action": model_action}))
        assert reply.decision == decision and charges(built) == [300, 100], model_action


# --- when nothing is linked ---------------------------------------------------------------------------------


def unlinked(built, reply):
    assert (reply.decision, reply.asked) == ("ask", "booking") and FROM_EARLIER not in reply.text
    assert charges(built) == [300, 100]


def test_a_colleagues_message_is_not_linked_to_my_booking():
    unlinked(*after_soap(MORE, sender="u4"))


def test_after_thirty_minutes_nothing_is_linked():
    unlinked(*after_soap(MORE, minutes=31))


@pytest.mark.parametrize("text, entities", [
    ("usi booking pe 100 ka towel charge 204", {}),  # a number nobody explains
    ("usi booking pe 100 towel, 100 wale ka", {}),  # the amount's number a second time
    ("usi booking pe 100 towel GS11400", {}),  # a booking the model missed
    ("usi booking pe 100 towel Rahul ka bhi", {}),  # a guest the model missed
    ("usi booking pe 100 towel om ko", {}),  # a two-letter guest name
    ("usi booking pe 100 towel charge mat lagana", {}),
    ("100 ka towel charge", {}),  # nothing points back
    ("towel charge 100 aur bhi", {}),  # "aur" is not the first word
    ("sorry 100 chahiye tha towel ka", {}),  # a corrected charge would be a second one
    ("usi booking pe 100 towel charge", {"room": "204"}),  # it names a room
    ("usi booking pe 100 towel charge", {"guest_name": "Rahul"}),
])  # fmt: skip
def test_anything_that_could_mean_another_booking_blocks_the_link(text, entities):
    built, reply = after_soap(pointing(amount=100, reason="towel", **entities), text=text)
    assert FROM_EARLIER not in reply.text and charges(built) == [300, 100]
    assert reply.asked != "confirm_linked"


def test_two_requests_in_one_message_are_not_linked():
    both = understood(*pointing(amount=100, reason="towel")["requests"],
                      *pointing(amount=60, reason="padlock")["requests"])  # fmt: skip
    built, reply = after_soap(both, text="usi booking pe 100 towel aur 60 padlock")
    assert FROM_EARLIER not in reply.text and charges(built) == [300, 100]


def test_one_request_per_message_is_the_most_that_is_linked():
    """Here nothing else would stop it: one number, which the charge explains."""
    both = understood(*pointing(amount=100, reason="towel")["requests"], request("maintenance_report", "act"))
    built, reply = after_soap(both, text="usi booking pe 100 ka towel charge bhi, AC bhi kharab hai")
    assert FROM_EARLIER not in reply.text and charges(built) == [300, 100]


@pytest.mark.parametrize("between", [
    understood(request("status_summary", "act")),  # about no booking
    understood(charge(booking_id="GS11400", amount=50, reason="water"),
               charge(amount=60, reason="padlock")),  # about two
])  # fmt: skip
def test_code_never_looks_further_back_than_the_senders_last_message(between):
    built = agent(SOAP, between, MORE)
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "something in between")
    reply = send(built, MORE_TEXT)
    assert reply.asked == "booking" and FROM_EARLIER not in reply.text


def test_ignored_chatter_in_between_does_not_break_the_link():
    built = agent(SOAP, understood(is_request=False), MORE)
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "chai ready hai")
    assert send(built, MORE_TEXT).asked == "confirm_linked"


def test_the_latest_of_two_bookings_is_the_one_meant():
    built = agent(SOAP, understood(charge(booking_id="GS11400", amount=50, reason="water")), MORE)
    send(built, "GS11500 pe 100 soap")
    send(built, "GS11400 pe 50 water")
    assert "to GS11400?" in send(built, MORE_TEXT).text


def test_still_links_only_to_the_same_kind_of_request():
    built, reply = after_soap(pointing("payment_stuck"), text="abhi bhi payment atka hai")
    assert reply.asked == "booking" and FROM_EARLIER not in reply.text


# --- a plain undo (D6) ------------------------------------------------------------------------------------


def undo_asked():
    return understood(request("undo", "ask", asked="booking"))


def test_a_plain_undo_with_one_change_undoes_it():
    """D6: the model asks which booking, and there is only one thing it could be."""
    built = agent(SOAP, undo_asked())
    send(built, dev("D6", 0))
    reply = send(built, dev("D6", 1))
    assert reply.claims_done and charges(built) == [300]


@pytest.mark.parametrize("text", ["undo karo", "Undo", "undo kar do bhai"])
def test_filler_beside_undo_is_fine(text):
    built = agent(SOAP, undo_asked())
    send(built, "100 soap")
    assert send(built, text).claims_done


@pytest.mark.parametrize("text", ["undo mat karo", "undo the towel one", "galti se undo ho gaya kya"])
def test_anything_more_than_undo_keeps_the_models_question(text):
    built = agent(SOAP, undo_asked())
    send(built, "100 soap")
    assert send(built, text).decision == "ask" and charges(built) == [300, 100]


def test_a_plain_undo_with_two_changes_does_not_pick_one():
    built = agent(SOAP, understood(charge(booking_id="GS11400", amount=50, reason="water")), undo_asked())
    send(built, "100 soap")
    send(built, "50 water")
    reply = send(built, "undo")
    assert reply.decision == "ask" and charges(built) == [300, 100]


# --- the words, and the switch ----------------------------------------------------------------------------


PHRASES = [(kind, phrase, source) for kind, phrases in policy.LINK_PHRASES.items()
           for phrase, source in phrases.items()]  # fmt: skip


@pytest.mark.parametrize("kind, phrase, source", PHRASES)
def test_every_pointing_back_phrase_comes_from_a_dev_case(kind, phrase, source):
    """D23: each names the case it was taken from."""
    case = next(c for c in run.load_cases(run.CASES_DIR / "dev.jsonl") if c["id"] == source)
    said = policy.said_plainly(" ".join(t["text"] for t in case["turns"]))
    assert re.search(policy.word_pattern(phrase), said)


@pytest.mark.parametrize("case_id, turn, kind", [
    ("H5", 1, "same_booking"), ("H5", 2, "and_also"), ("D5", 1, "correction"), ("F2", 1, "still"),
    ("H5", 0, None), ("D5", 0, None), ("F2", 0, None),
])  # fmt: skip
def test_which_messages_point_back(case_id, turn, kind):
    assert policy.pointing_back(dev(case_id, turn)) == kind


def test_the_new_sentences_exist_in_all_three_languages():
    wanted = {"linked.from", "ask.confirm_linked", "still.again"}
    for language in replies.TEXT:
        assert wanted <= set(replies.TEXT[language])
    assert "undo" in memory.ANSWER_WORDS


def test_without_the_part_the_agent_asks_which_booking_as_before():
    built = agent(SOAP, MORE, without=("followups",))
    send(built, "100 soap")
    reply = send(built, MORE_TEXT)
    assert (reply.asked, charges(built)) == ("booking", [300, 100]) and not untouched(built)
    assert FROM_EARLIER not in reply.text


# --- the model cannot tell what "still not working" is about (found on replay: F2) ------------------------


def vague():
    return understood(request("other", "ask", asked="booking"))


def test_still_not_working_is_understood_from_the_fix_that_was_just_made():
    """F2, as the model reads it with v2's prompt: "other", which booking?"""
    built, reply = reset_then(vague())
    assert (reply.decision, reply.priority) == ("escalate", "P2") and "not repeated" in reply.text
    assert resets(built) == 1 and len(cards(built)) == 1 and built.rows()[-1]["intent"] == "locker_reset"


def test_a_vague_still_never_leads_to_a_change():
    """With no fix made, the vague message stays a question: the earlier request is not run from it."""
    held_back = understood(request("locker_reset", "ask", asked="unclear", locker=12))
    built = agent(held_back, vague())
    send(built, "locker 12 dekho")
    reply = send(built, dev("F2", 1))
    assert reply.decision == "ask" and untouched(built) and cards(built) == [] and resets(built) == 0


def test_a_vague_still_from_a_colleague_is_not_linked():
    built, reply = reset_then(vague(), sender="u4")
    assert reply.decision == "ask" and resets(built) == 1 and cards(built) == []


# --- a charge raised by editing the message (D9, E8, D30) --------------------------------------------------


def edit(built, text, message=1, *, minutes=1, sender="u1"):
    """The sender edits the message `message`, `minutes` after the latest one."""
    built.updates += 1
    built.minutes = getattr(built, "minutes", 0) + minutes
    when = START + timedelta(minutes=built.minutes)
    event = core.Event(built.updates, message, "hostel", "H1", sender, "edit", text, when, when)
    return built.agent.handle(event)


def towel(amount, **entities):
    return understood(charge(amount=amount, **entities))


def edited(total=300, *answers, **entities):
    built = agent(towel(200), towel(total, **entities), *answers)
    send(built, dev("D9", 0))
    return built, edit(built, dev("D9", 1))


def test_the_edit_alone_changes_nothing_and_says_how_to_have_the_rest():
    """E8."""
    built, reply = edited()
    assert (reply.decision, reply.claims_done) == ("act", False) and charges(built) == [300, 200]
    assert "already acted" in reply.text and "If the total should be Rs 300, say so" in reply.text


@pytest.mark.parametrize("insisting", ["haan bhai, total 300 hi lagana hai", "haan", "total 300"])
def test_insisting_adds_only_the_difference(insisting):
    """D9."""
    built, _ = edited()
    reply = send(built, insisting)
    assert reply.claims_done and "Rs 100" in reply.text and charges(built) == [300, 200, 100]
    assert len(built.asked) == 2 and open_now(built) == []


def test_a_difference_as_large_as_the_first_charge_is_added_once_not_called_a_repeat():
    built, _ = edited(400)
    assert send(built, "haan").claims_done and charges(built) == [300, 200, 200]


def test_a_difference_that_passes_the_days_limit_is_not_added_by_the_agent():
    built, _ = edited(600)
    reply = send(built, "haan")
    assert reply.decision == "escalate" and charges(built) == [300, 200]


@pytest.mark.parametrize("message", ["300", "haan 200 hi", "total", "haan aur AC bhi kharab hai"])
def test_something_else_is_not_taken_as_insisting(message):
    built, _ = edited(300, understood(is_request=False))
    send(built, message)
    assert charges(built) == [300, 200]


def test_no_drops_it():
    built, _ = edited()
    assert send(built, "nahi").decision == "act" and charges(built) == [300, 200] and open_now(built) == []


@pytest.mark.parametrize("reply_to", [None, 1])
def test_only_the_person_who_edited_can_insist(reply_to):
    built, _ = edited(300, understood(is_request=False))
    send(built, "haan", "u4", reply_to=reply_to)
    assert charges(built) == [300, 200]


def test_after_thirty_minutes_there_is_nothing_to_insist_on():
    built, _ = edited(300, understood(is_request=False))
    send(built, "haan", minutes=31)
    assert charges(built) == [300, 200]


def test_a_charge_undone_before_the_edit_gets_no_offer_of_a_difference():
    built = agent(towel(200), understood(request("undo", "act")), towel(300), understood(is_request=False))
    send(built, "add 200 towel")
    send(built, "undo")
    reply = edit(built, "add 300 towel")
    assert "say so" not in reply.text and open_now(built) == []
    send(built, "haan")
    assert charges(built) == [300]


def test_if_the_first_charge_was_undone_the_difference_is_not_added():
    """Rs 100 alone would not be the Rs 300 asked for."""
    built, _ = edited()
    tools.undo_last_action(built.conn, "H1", booking_id="GS11500",
                           call=tools.Call("outside", "u1", START.isoformat(), auto=True))  # fmt: skip
    reply = send(built, "haan")
    assert reply.decision == "escalate" and "bill has changed" in reply.text and charges(built) == [300]
    assert len(cards(built)) == 1


def test_if_someone_added_more_in_between_the_difference_is_not_added():
    built, _ = edited(300, towel(50))
    send(built, "GS11500 pe 50 towel add karo", "u4")
    reply = send(built, "haan")
    assert reply.decision == "escalate" and charges(built) == [300, 200, 50]


@pytest.mark.parametrize("entities", [
    {"booking_id": "GS11400"}, {"reason": "laundry"}, {"amount": 200}, {"amount": None}, {"amount": -300},
])  # fmt: skip
def test_no_offer_unless_only_the_amount_went_up(entities):
    second = charge(amount=300)
    built = agent(towel(200), understood(second | {"entities": second["entities"] | entities}),
                  understood(is_request=False))  # fmt: skip
    send(built, "add 200 towel")
    reply = edit(built, "edited")
    assert "say so" not in reply.text and open_now(built) == []
    send(built, "haan")
    assert charges(built) == [300, 200]


def test_a_second_edit_replaces_the_first_offer():
    built = agent(towel(200), towel(300), towel(250))
    send(built, "add 200 towel")
    edit(built, "add 300 towel")
    edit(built, "add 250 towel")
    assert len(open_now(built)) == 1
    assert send(built, "haan").claims_done and charges(built) == [300, 200, 50]


def test_a_lowered_charge_changes_nothing_and_points_to_undo():
    built, reply = edited(150)
    assert reply.decision == "act" and "send undo" in reply.text and charges(built) == [300, 200]
    assert open_now(built) == [] and cards(built) == []


def test_a_charge_lowered_after_undo_has_closed_goes_to_a_person():
    built = agent(towel(200), towel(150))
    send(built, "add 200 towel")
    reply = edit(built, "add 150 towel", minutes=31)
    assert (reply.decision, reply.priority) == ("escalate", "P2") and charges(built) == [300, 200]
    assert "lowered" in buttons.card_text(built.conn, cards(built)[0]["id"])


def test_without_the_part_an_edit_is_only_reported():
    built = agent(towel(200), towel(300), without=("followups",))
    send(built, "add 200 towel")
    reply = edit(built, "add 300 towel")
    assert "say so" not in reply.text and open_now(built) == []
