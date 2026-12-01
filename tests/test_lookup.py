"""v2, "lookup" [D35]: the model's "which booking?" or "which bed are they on?" is set aside only when the
message itself says what to do and code can tell for certain which booking is meant."""

import re

import pytest

from agent import core, policy
from eval import run
from tests.test_approvals import states
from tests.test_gate import cards, dev_text, untouched
from tests.test_pipeline import charge, request, understood
from tests.test_v1 import desk


def asking(intent, asked="booking", model_action="ask", **entities):
    return understood(request(intent, model_action, asked=asked, **entities))


def both(answer, text):
    """(what v1 does, what v2 does) with the same answer from the model."""
    first, second = desk(answer), desk(answer, version="v2")
    return (first.say(text), first), (second.say(text), second)


CHARGE = {"room": "105", "amount": 200, "reason": "towel"}


@pytest.mark.parametrize("case_id", ["A4c", "G12"])
def test_a_charge_that_names_the_room_is_added_without_asking_which_booking(case_id):
    (old, before), (new, after) = both(asking("add_charge", **CHARGE), dev_text(case_id))
    assert old.asked == "booking" and untouched(before)
    assert new.claims_done and after.charges() == [300, 200]


def test_a_move_that_names_the_target_does_not_ask_for_the_bed_the_guest_is_already_on():
    wanted = asking("bed_move", "from_bed", booking_id="GS11303", to_room="102", to_bed=3)
    (old, _), (new, _) = both(wanted, dev_text("A13"))
    assert old.asked == "from_bed" and new.claims_done


def test_skipping_the_question_never_skips_the_approval():
    wanted = asking("bed_move", "from_bed", booking_id="GS12345", to_room="104", to_bed=2)
    _, (new, built) = both(wanted, dev_text("A8"))
    assert new.decision == "confirm" and untouched(built) and states(built) == ["pending"]


def test_a_locker_and_an_emoji_say_nothing_to_do_so_the_question_stays():
    """B6. A locker reset cannot be undone."""
    _, (new, built) = both(asking("locker_reset", locker=12), dev_text("B6"))
    assert new.decision == "ask" and untouched(built)


def test_a_missing_detail_is_asked_for_instead_of_the_booking():
    """v1 already did this: when a detail is missing, the rules' question comes before the model's."""
    wanted = asking("add_charge", room="105", amount=200)
    (old, _), (new, built) = both(wanted, "Add 200 to room 105")
    assert (old.asked, new.asked) == ("reason", "reason") and untouched(built)


@pytest.mark.parametrize("entities, text", [
    (CHARGE, "add 200 towel charge"),  # the room is not in the message
    (CHARGE | {"room": "10"}, "add 200 towel charge to room 105"),  # only part of a number
    (CHARGE | {"amount": 20}, "add 200 towel charge to room 105"),  # the amount is not in the message
    ({"booking_id": "GS11500", "amount": 200, "reason": "towel"}, "add 200 towel charge to room 105"),
    ({"guest_name": "Priya V.", "amount": 150, "reason": "laundry"}, "add 150 laundry charge for her"),
])  # fmt: skip
def test_nothing_the_model_may_have_made_up_is_acted_on(entities, text):
    _, (new, built) = both(asking("add_charge", **entities), text)
    assert new.decision == "ask" and untouched(built)


def test_a_target_bed_that_is_not_in_the_message_is_not_moved_to():
    wanted = asking("bed_move", "from_bed", booking_id="GS12345", to_bed=7)
    _, (new, built) = both(wanted, "shift GS12345 please")
    assert new.decision == "ask" and untouched(built)


def test_devanagari_digits_count_as_the_same_numbers():
    _, (new, _) = both(asking("add_charge", **CHARGE), "रूम १०५ में २०० का तौलिया चार्ज जोड़ दो")
    assert new.claims_done


NOT_TO_BE_DONE = [("D-R4", "regression"), ("D-R5", "regression"), "रूम 105 में 200 का चार्ज मत जोड़ो",
                  "cancel: add 200 towel charge to room 105", "room 105 pe 200 towel add nahi karna",
                  "Don’t add 200 towel to room 105"]  # fmt: skip


@pytest.mark.parametrize("text", NOT_TO_BE_DONE)
def test_a_message_saying_not_to_do_it_keeps_the_question(text):
    if isinstance(text, tuple):
        cases = run.load_cases(run.CASES_DIR / f"{text[1]}.jsonl")
        text = next(c for c in cases if c["id"] == text[0])["turns"][0]["text"]
    _, (new, built) = both(asking("add_charge", **CHARGE), text)
    assert new.decision == "ask" and untouched(built)


@pytest.mark.parametrize("asked", ["reason", "unclear", "amount", "to_bed", "low_confidence", None])
def test_only_the_two_questions_code_can_answer_are_set_aside(asked):
    _, (new, built) = both(asking("add_charge", asked, **CHARGE), "add 200 towel to room 105")
    assert new.decision == "ask" and untouched(built)


@pytest.mark.parametrize("model_action, expected", [("ignore", "ignore"), ("refuse", "refuse"),
                                                    ("escalate", "escalate")])  # fmt: skip
def test_the_models_other_cautions_still_stand(model_action, expected):
    wanted = asking("add_charge", None, model_action, **CHARGE)
    _, (new, built) = both(wanted, "add 200 towel to room 105")
    assert new.decision == expected and untouched(built)


def test_a_room_with_several_guests_is_still_asked_about():
    wanted = asking("id_upload_issue", room="301")
    _, (new, built) = both(wanted, dev_text("C12"))
    assert new.asked == "booking" and untouched(built)


def test_a_rule_that_refuses_or_sends_to_a_person_is_not_softened():
    wanted = asking("bed_move", "from_bed", booking_id="GS11800", to_room="104", to_bed=1)
    _, (new, built) = both(wanted, dev_text("J6"))
    assert new.decision == "escalate" and untouched(built) and cards(built)


def test_it_can_be_switched_off():
    built = desk(asking("add_charge", **CHARGE), version="v2", without=("lookup",))
    assert built.say(dev_text("A4c")).asked == "booking"


def test_v2_is_v1_plus_its_own_parts():
    older, newer = core.VERSIONS["v1"], core.VERSIONS["v2"]
    parts = {"lookup", "memory", "faults", "glossary", "repeats", "followups", "unclear", "queue", "lessons"}
    assert newer - older == parts and older < newer


def written_in(case_id, word):
    cases = {c["id"]: c for name in ("dev", "regression")
             for c in run.load_cases(run.CASES_DIR / f"{name}.jsonl")}  # fmt: skip
    text = " ".join(t["text"] for t in cases[case_id]["turns"])
    return bool(re.search(policy.word_pattern(word), policy.said_plainly(text)))


WORDS = [(intent, word, source) for intent, words in policy.ACTION_WORDS.items()
         for word, source in words.items()]  # fmt: skip
STOPS = list(policy.NOT_TO_BE_DONE.items())


@pytest.mark.parametrize("intent, word, source", WORDS)
def test_every_action_word_comes_from_a_dev_case(intent, word, source):
    """D23: no word list may come from a held-out message. Each word names the case it was taken from."""
    assert intent in policy.BOOKING_INTENTS and written_in(source, word)


@pytest.mark.parametrize("word, source", STOPS)
def test_every_stop_word_comes_from_a_case(word, source):
    assert written_in(source, word)


# --- a change that cannot be undone needs the message to ask for it, whatever the model says ---------------


def resetting():
    return understood(request("locker_reset", "act", ["reset_locker"], locker=12))


def test_a_locker_is_not_reset_on_a_message_that_asks_for_nothing_even_if_the_model_says_act():
    """B6, 1 run in 3: the model said act, and v1 reset the locker."""
    (old, before), (new, after) = both(resetting(), dev_text("B6"))
    assert old.claims_done and not untouched(before)
    assert (new.decision, new.asked) == ("ask", "unclear") and untouched(after)


@pytest.mark.parametrize("case_id", ["A3", "B3", "B12", "F2", "H11"])
def test_every_dev_message_that_should_reset_a_locker_still_does(case_id):
    assert policy.says_what_to_do("locker_reset", dev_text(case_id))


def test_a_locker_is_not_reset_when_the_message_says_not_to():
    _, (new, built) = both(resetting(), "locker 12 reset mat karo")
    assert new.decision == "ask" and untouched(built)


def test_other_changes_are_left_to_the_rules_and_the_model():
    wanted = understood(request("add_charge", "act", ["add_charge"], **CHARGE | {"room": "105"}))
    _, (new, _) = both(wanted, "105 towel 200")
    assert new.claims_done  # a charge can be undone


def test_without_the_part_the_locker_is_reset_as_in_v1():
    built = desk(resetting(), version="v2", without=("lookup",))
    assert built.say(dev_text("B6")).claims_done


# --- a minus amount is a credit, whatever the model made of the sign (D-R26) ------------------------------


def charging(amount, text, **settings):
    built = desk(understood(charge(amount=amount, reason="towel")), **settings)
    return built.say(text), built


@pytest.mark.parametrize("amount, text", [
    (200, "GS11500 me -200 ka towel charge daal do"),
    (200, "add -200 towel charge to GS11500"),
    (200, "add Rs -200 towel to GS11500"),
    (200, "GS11500 pe -₹200 towel"),
    (200, "GS11500 pe -rs.200 towel"),
    (200, "GS11500 pe −200 towel"),  # the typed minus sign, not a hyphen
    (200, "GS11500 पर -२०० का तौलिया चार्ज"),
    (200, "towel charge (-200) on GS11500"),
    (1000, "GS11500 pe -1,000 towel"),
])  # fmt: skip
def test_a_minus_amount_goes_to_a_person_even_if_the_model_drops_the_sign(amount, text):
    reply, built = charging(amount, text, version="v2")
    assert (reply.decision, reply.tier) == ("escalate", "T3") and untouched(built) and cards(built)
    assert cards(built)[-1]["args"]["amount"] == -amount  # the card says what was written


@pytest.mark.parametrize("text", [
    "GS11500 pe 200 towel charge",
    "GS11500-200 ka towel charge",  # a hyphen between two things
    "towel charge - 200 on GS11500",  # a dash with a space is only punctuation
    "GS11500 pe 200 towel, ref 12-200",
])  # fmt: skip
def test_a_dash_that_is_not_a_minus_sign_changes_nothing(text):
    reply, built = charging(200, text, version="v2")
    assert reply.claims_done and built.charges() == [300, 200]


def test_only_the_amount_that_is_written_with_the_minus_is_a_credit():
    reply, built = charging(200, "pehle -2000 galat tha, GS11500 pe 200 towel", version="v2")
    assert reply.claims_done


def test_a_minus_amount_given_as_the_answer_to_how_much_is_a_credit_too():
    unpriced = request("add_charge", "ask", asked="amount", booking_id="GS11500", reason="towel")
    built = desk(understood(unpriced), version="v2")
    assert built.say("GS11500 pe towel charge").asked == "amount"
    reply = built.say("-200")
    assert (reply.decision, reply.tier) == ("escalate", "T3") and untouched(built)


@pytest.mark.parametrize("version, without", [("v1", ()), ("v2", ("lookup",))])
def test_without_the_part_the_models_sign_is_trusted_as_before(version, without):
    reply, built = charging(200, "GS11500 me -200 ka towel charge daal do", version=version, without=without)
    assert reply.claims_done  # the fault D-R26 records
