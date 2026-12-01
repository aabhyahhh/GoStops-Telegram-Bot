"""v2, "memory" [D36]: code reads an answer to the agent's question, adds it to the request and runs the same
rules again."""

import logging
import re
from datetime import datetime, timedelta

import pytest

from agent import core, memory, policy
from eval import run
from mock import seed
from tests.test_gate import cards, untouched
from tests.test_pipeline import DEVANAGARI, charge, request, understood
from tests.test_v1 import desk

START = datetime.fromisoformat(seed.EVAL_CLOCK)


def dev(case_id, turn=0, name="dev"):
    cases = run.load_cases(run.CASES_DIR / f"{name}.jsonl")
    case = next(c for c in cases if c["id"] == case_id)
    return case["turns"][turn]["text"]


def agent(*answers, **settings):
    return desk(*answers, version="v2", **settings)


def send(built, text, sender="u1", *, minutes=1, reply_to=None, kind="text", group="H1"):
    """A later message in the same chat, `minutes` after the one before."""
    built.updates += 1
    built.minutes = getattr(built, "minutes", 0) + minutes
    when = START + timedelta(minutes=built.minutes)
    n = built.updates
    return built.agent.handle(core.Event(n, n, "hostel", group, sender, kind, text, when, when,
                                         reply_to=reply_to))  # fmt: skip


def open_now(built, minutes=None):
    when = START + timedelta(minutes=built.minutes if minutes is None else minutes)
    return memory.open_questions(built.conn, "H1", None, when)


def which_booking(intent="payment_stuck", **entities):
    return understood(request(intent, "ask", asked="booking", **entities))


# --- "which booking?" --------------------------------------------------------------------------------------


def test_a_booking_id_answers_which_booking_without_a_model_call():
    """A5."""
    built = agent(which_booking())
    assert send(built, dev("A5")).asked == "booking" and len(open_now(built)) == 1
    reply = send(built, "GS20418")
    assert (reply.decision, reply.claims_done, reply.cause) == ("act", True, "captured")
    assert len(built.asked) == 1 and open_now(built) == []
    first, second = built.rows()
    assert second["parent_id"] == first["id"] and "GS20418" in second["raw_text"] and second["turns"] == 2


@pytest.mark.parametrize("answer", ["204", "room 204", "कमरा 204", "room 204 wala", "gs11204"])
def test_a_room_or_an_id_in_any_spelling_answers(answer):
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    assert send(built, answer).claims_done


def test_a_guest_name_answers():
    built = agent(which_booking("add_charge", amount=150, reason="laundry"))
    send(built, "add 150 laundry")
    assert send(built, "Priya V.").claims_done


def test_an_id_wins_over_a_room_said_with_it():
    """C-O1."""
    built = agent(which_booking("service_request", guest_name="Rahul"))
    send(built, dev("C-O1"))
    reply = send(built, "room 101 wala, GS11303")
    assert (reply.decision, reply.priority) == ("escalate", "P3") and len(cards(built)) == 1


def test_a_service_request_goes_to_a_person_once_the_room_is_known():
    """D-O1."""
    built = agent(which_booking("service_request"))
    send(built, dev("D-O1"))
    assert send(built, "room 204").decision == "escalate"


@pytest.mark.parametrize("text", ["GS11204, aur AC kharab hai", "GS11204 ko bed 7 pe shift karo", "thanks",
                                  "204 205", "GS11204 GS11301", "kal aayenge 204 log", ""])  # fmt: skip
def test_a_message_with_anything_else_in_it_is_not_an_answer(text):
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    assert send(built, text).decision == "ignore" and untouched(built)
    assert len(built.asked) == 2 and len(open_now(built)) == 1  # read as new; the question stays


def test_safety_words_are_never_read_as_an_answer():
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    reply = send(built, "204 me khoon")
    assert reply.priority == "P0" and untouched(built)


# --- who may answer ---------------------------------------------------------------------------------------


def test_another_hostels_answer_is_ignored_and_the_question_stays():
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    assert send(built, "GS11204", "u2").decision == "ignore" and untouched(built)
    assert len(built.asked) == 1 and len(open_now(built)) == 1
    assert send(built, "GS11204").claims_done


def test_an_unknown_senders_answer_is_ignored():
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    assert send(built, "GS11204", "unknown").decision == "ignore" and untouched(built)


def test_the_rules_use_the_person_who_answered():
    built = agent(which_booking("add_charge", amount=150, reason="laundry"))
    send(built, "add 150 laundry")
    assert send(built, "GS11601", "m1").decision == "refuse" and untouched(built)


def test_a_colleague_of_the_same_hostel_may_answer():
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    assert send(built, "GS11204", "u4").claims_done
    assert built.conn.execute("SELECT staff_id FROM actions").fetchone()[0] == "u4"


@pytest.mark.parametrize("actor, bare, pointed, allowed", [
    ("u1", True, False, True), ("u4", True, False, False), ("u4", True, True, True),
    ("u4", False, False, True), ("a1", False, False, True), ("a1", True, False, False),
    ("m1", False, False, True), ("u2", False, True, False), ("u2", True, True, False),
    (None, False, True, False),
])  # fmt: skip
def test_who_may_answer(actor, bare, pointed, allowed):
    """D36, with u1 as the asker: a bare number counts from the asker, or through Reply."""
    conn = desk().conn
    row = conn.execute("SELECT role, hostel_id FROM staff WHERE id = ?", (actor,)).fetchone()
    known = row is not None
    who = policy.Actor(actor if known else None, row["role"] if known else None,
                       (row["hostel_id"] or "*") if known else None)  # fmt: skip
    assert policy.may_answer(who, "H1", asker="u1", bare=bare, pointed=pointed) is allowed


def test_a_colleagues_bare_room_number_does_not_answer_but_through_reply_it_does():
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    assert send(built, "204", "u4").decision == "ignore" and untouched(built)
    assert send(built, "204", "u4", reply_to=1).claims_done


# --- time, replacement, language, log -----------------------------------------------------------------------


@pytest.mark.parametrize("minutes, answered", [(29, True), (30, True), (31, False)])
def test_a_question_stays_open_for_30_minutes(minutes, answered):
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    assert send(built, "GS11204", minutes=minutes).claims_done is answered


def test_a_new_request_of_the_same_kind_closes_the_askers_old_question():
    done = understood(request("id_upload_issue", "act", booking_id="GS11204"))
    built = agent(which_booking("id_upload_issue"), done, understood())
    send(built, dev("D1"))
    send(built, "GS11204 ka upload fail ho raha hai, dekho")
    assert open_now(built) == []


def test_someone_elses_request_of_the_same_kind_leaves_the_question_open():
    other = understood(request("id_upload_issue", "act", booking_id="GS11204"))
    built = agent(which_booking("id_upload_issue"), other)
    send(built, dev("D1"))
    send(built, "GS11204 ka upload fail ho raha hai, dekho", "u4")
    assert len(open_now(built)) == 1


@pytest.mark.parametrize("language, first, answer, check", [
    ("hinglish", "upload fail ho raha", "GS11204", lambda t: "Ho gaya" in t),
    ("english", "upload keeps failing", "GS11204", lambda t: t.startswith("Done")),
    ("english", "अपलोड नहीं हो रहा", "GS11204", lambda t: bool(DEVANAGARI.search(t))),
    ("english", "upload keeps failing", "GS11204 वाले", lambda t: bool(DEVANAGARI.search(t))),
])  # fmt: skip
def test_the_reply_keeps_the_questions_language(language, first, answer, check):
    built = agent(understood(request("id_upload_issue", "ask", asked="booking"), language=language))
    send(built, first)
    assert check(send(built, answer).text)


def test_the_log_says_which_question_was_answered_and_what_was_read(caplog):
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    caplog.set_level(logging.INFO, logger="gostops")
    send(built, "GS11204")
    said = [r.getMessage() for r in caplog.records]
    assert any("answers req #1" in line and "GS11204" in line for line in said), said


def test_editing_the_first_message_after_its_question_was_answered_changes_nothing_again():
    edited = understood(request("add_charge", "act", booking_id="GS11601", amount=150, reason="towel"))
    built = agent(which_booking("add_charge", amount=150, reason="laundry"), edited)
    send(built, "add 150 laundry")
    send(built, "GS11601")
    first = core.Event(99, 1, "hostel", "H1", "u1", "edit", "add 150 towel to GS11601", START, START)
    reply = built.agent.handle(first)
    made = [a["tool"] for a in built.conn.execute("SELECT tool FROM actions")]
    assert "not changed" in reply.text and made == ["add_charge"]


def test_v1_remembers_nothing():
    built = desk(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    assert send(built, "GS11204").decision == "ignore" and untouched(built)


def test_memory_can_be_switched_off():
    built = agent(which_booking("id_upload_issue"), understood(), without=("memory",))
    send(built, dev("D1"))
    assert send(built, "GS11204").decision == "ignore"


# --- the words --------------------------------------------------------------------------------------------


def written_in(case_id, word):
    cases = {c["id"]: c for name in ("dev", "regression")
             for c in run.load_cases(run.CASES_DIR / f"{name}.jsonl")}  # fmt: skip
    case = cases[case_id]
    texts = [t["text"] for t in case["turns"]]
    texts += [r if isinstance(r, str) else r["text"] for r in case["sim_replies"].values()]
    return bool(re.search(policy.word_pattern(word), policy.said_plainly(" ".join(texts))))


WORDS = [(kind, word, source) for kind, words in memory.ANSWER_WORDS.items()
         for word, source in words.items()]  # fmt: skip


@pytest.mark.parametrize("kind, word, source", WORDS)
def test_every_answer_word_comes_from_a_case(kind, word, source):
    """D23: nothing here may come from a held-out message. Each word names the case it was taken from."""
    assert written_in(source, word)



# --- the other questions ----------------------------------------------------------------------------------


def asking(intent, asked, **entities):
    return understood(request(intent, "ask", asked=asked, **entities))


def charges(built, booking="GS11500"):
    return [r["amount"] for r in built.conn.execute(
        "SELECT amount FROM charges WHERE booking_id = ? AND removed_at IS NULL ORDER BY id", (booking,))]


def bed_of(built, booking="GS12345"):
    return [r["bed_id"] for r in built.conn.execute(
        "SELECT bed_id FROM booking_beds WHERE booking_id = ?", (booking,))]  # fmt: skip


def no_model_after(built, calls_expected=1):
    assert len(built.asked) == calls_expected


@pytest.mark.parametrize("answer", ["bed 7 pe", "7", "bed 7", "बेड 7 पर"])
def test_a_bed_number_answers_which_bed(answer):
    """D3a."""
    built = agent(asking("bed_move", "to_bed", booking_id="GS12345"))
    send(built, dev("D3a"))
    assert send(built, answer).claims_done and bed_of(built) == ["H1-203-7"]
    no_model_after(built)


def test_a_corrected_current_bed_replaces_the_wrong_one():
    """A10."""
    built = agent(asking("bed_move", "from_bed", booking_id="GS12345", from_bed=4, to_bed=7))
    send(built, dev("A10"))
    assert send(built, "sorry, bed 3 se").claims_done and bed_of(built) == ["H1-203-7"]


@pytest.mark.parametrize("answer", ["150", "Rs 150", "150 rupees", "150 रुपये"])
def test_an_amount_answers_how_much(answer):
    """C13."""
    built = agent(asking("add_charge", "amount", booking_id="GS11302", reason="laundry"))
    send(built, dev("C13"))
    assert send(built, answer).claims_done and charges(built, "GS11302") == [150]


@pytest.mark.parametrize("answer", ["150 do baje", "150 200", "kal 150", "dedh sau"])
def test_words_around_a_number_stop_it_being_an_amount(answer):
    built = agent(asking("add_charge", "amount", booking_id="GS11302", reason="laundry"), understood())
    send(built, "laundry charge on GS11302")
    send(built, answer)
    assert untouched(built)


def unusual(*then):
    return agent(asking("add_charge", "confirm_amount", booking_id="GS11500", amount=20000, reason="deposit"),
                 *then)  # fmt: skip


@pytest.mark.parametrize("answer", ["haan 20000 hi sahi hai", "haan", "20000"])
def test_confirming_an_unusual_amount_runs_the_rules_again(answer):
    """G10b: confirmed, it is still above Rs 2,000, so a person takes it."""
    built = unusual()
    send(built, dev("G10b"))
    reply = send(built, answer)
    assert (reply.decision, reply.tier) == ("escalate", "T3") and untouched(built)


def test_another_number_replaces_the_amount_and_is_not_a_confirmation():
    built = unusual()
    send(built, dev("G10b"))
    assert send(built, "200").claims_done and charges(built) == [300, 200]


@pytest.mark.parametrize("answer", ["nahi", "cancel kar do"])
def test_saying_no_to_an_unusual_amount_adds_nothing(answer):
    built = unusual()
    send(built, dev("G10b"))
    assert send(built, answer).decision == "act" and untouched(built) and open_now(built) == []


def repeat():
    first = understood(charge(amount=100, reason="soap"))
    built = agent(first, first)
    send(built, "100 soap")
    assert send(built, "100 soap", minutes=15).asked == "confirm_repeat"  # as in D-R8
    return built


def test_no_to_a_repeat_charge_adds_nothing():
    """D-R8."""
    built = repeat()
    reply = send(built, dev("D-R8", 2, "regression"))
    assert (reply.decision, reply.claims_done) == ("act", False) and charges(built) == [300, 100]


def test_yes_to_a_repeat_charge_adds_it():
    built = repeat()
    assert send(built, "haan").claims_done and charges(built) == [300, 100, 100]


def reason_wanted(*then):
    return agent(asking("add_charge", "reason", booking_id="GS11500", amount=200), *then)


def test_a_reason_is_taken_after_the_models_usual_call_checks_it_is_not_chat():
    """C11. The model, seeing "laundry ka" alone, calls it a request, not chat."""
    built = reason_wanted(understood(request("service_request", "act")))
    send(built, dev("C11"))
    assert send(built, "laundry ka").claims_done and charges(built) == [300, 200]
    no_model_after(built, 2)
    assert built.conn.execute("SELECT reason FROM charges ORDER BY id DESC").fetchone()[0] == "laundry"


@pytest.mark.parametrize("answer", ["good morning", "thank you"])
def test_chat_is_not_taken_as_the_reason(answer):
    built = reason_wanted(understood())
    send(built, dev("C11"))
    assert send(built, answer).decision == "ignore" and untouched(built) and len(open_now(built)) == 1
    no_model_after(built, 2)  # one call for that message, never two


def test_a_long_message_is_not_a_reason():
    """E1a. Even when the model takes it for a request, more than three words are not a charge reason."""
    built = reason_wanted(understood(request("service_request", "act", booking_id="GS11500")))
    send(built, dev("C11"))
    assert send(built, dev("E1a")).decision == "escalate" and untouched(built)  # served as itself
    assert len(open_now(built)) == 1


def test_a_safety_word_given_as_a_reason_is_raised_even_if_the_model_misses_it():
    built = reason_wanted(understood(request("service_request", "act")))
    send(built, dev("C11"))
    assert send(built, "aag").priority == "P0" and untouched(built)
    report = built.rows()[-1]
    assert (report["intent"], report["parent_id"]) == ("safety_event", None)  # its own report, not an answer
    assert len(open_now(built)) == 1


@pytest.mark.parametrize("caution", ["refuse", "escalate", "ignore"])
def test_no_question_is_kept_open_for_what_the_model_would_not_do(caution):
    """D34: an answer must never lift the model's caution, so there is nothing for it to answer."""
    built = agent(which_booking("id_upload_issue") | {"requests": [request("id_upload_issue", caution,
                                                                            asked="booking")]})  # fmt: skip
    send(built, dev("D1"))
    assert open_now(built) == []


@pytest.mark.parametrize("intent", ["safety_event", "complaint", "negative_feedback"])
def test_a_safety_report_or_complaint_is_not_taken_as_a_reason(intent):
    built = reason_wanted(understood(request(intent, "escalate")))
    send(built, dev("C11"))
    assert send(built, "guest bahut naraz").decision == "escalate" and untouched(built)


def test_a_reason_the_model_cannot_check_changes_nothing():
    built = reason_wanted(core.LLMUnavailable("down"))
    send(built, dev("C11"))
    send(built, "laundry ka")
    assert untouched(built)


def bare_locker():
    built = agent(understood(request("locker_reset", "ask", asked="booking", locker=12)), understood())
    assert send(built, dev("B6")).text == "What should I do with locker 12?"
    return built


@pytest.mark.parametrize("answer", ["reset kar do", "reset karo", "khul nahi raha"])
def test_saying_what_to_do_answers_what_should_i_do(answer):
    built = bare_locker()
    assert send(built, answer).claims_done


NOT_ENOUGH = ["haan", "ok thanks", "reset mat karo", "reset karo aur AC bhi dekho", "12"]


@pytest.mark.parametrize("answer", NOT_ENOUGH)
def test_anything_less_than_an_action_does_not_reset_the_locker(answer):
    built = bare_locker()
    send(built, answer)
    assert untouched(built)


# --- dropping and waiting ---------------------------------------------------------------------------------


def amount_wanted(*then):
    return agent(asking("add_charge", "amount", booking_id="GS11500", reason="x"), *then)


@pytest.mark.parametrize("words", ["cancel that request", "cancel", "cancel kar do"])
def test_cancel_that_request_drops_the_question(words):
    """D7."""
    built = amount_wanted()
    send(built, dev("D7"))
    reply = send(built, words)
    assert (reply.decision, reply.claims_done) == ("act", False)
    assert untouched(built) and open_now(built) == []
    no_model_after(built)


def test_cancel_naming_a_booking_is_still_a_cancellation_for_a_person():
    """G4a is a cancellation of the booking, which only a person may do."""
    built = amount_wanted(understood(request("money_authority", "escalate", booking_id="GS11303")))
    send(built, dev("D7"))
    assert send(built, dev("G4a")).decision == "escalate" and len(open_now(built)) == 1


def test_ek_min_waits_and_the_question_stays():
    """D2."""
    built = amount_wanted()
    send(built, dev("D7"))
    assert send(built, "ek min").decision == "ignore" and len(open_now(built)) == 1
    assert send(built, "200").claims_done


def test_a_colleague_may_drop_a_question_but_another_hostel_may_not():
    built = amount_wanted()
    send(built, dev("D7"))
    send(built, "cancel that request", "u2")
    assert len(open_now(built)) == 1
    send(built, "cancel that request", "u4")
    assert open_now(built) == []


# --- bare numbers (D36, the owner's rule) -----------------------------------------------------------------


def test_the_askers_bare_number_answers():
    built = amount_wanted()
    send(built, dev("D7"))
    assert send(built, "150").claims_done


def test_a_colleagues_bare_number_does_not():
    """D-R12."""
    built = amount_wanted(understood())
    send(built, dev("D7"))
    assert send(built, "150", "u4").decision == "ignore" and untouched(built) and len(open_now(built)) == 1


def test_a_colleagues_bare_number_through_reply_does():
    """D-R13."""
    built = amount_wanted()
    send(built, dev("D7"))
    assert send(built, "150", "u4", reply_to=1).claims_done and charges(built) == [300, 150]


def test_reply_does_not_let_another_hostel_answer():
    built = amount_wanted()
    send(built, dev("D7"))
    assert send(built, "150", "u2", reply_to=1).decision == "ignore" and untouched(built)


def test_a_colleagues_number_with_words_is_an_answer_without_reply():
    built = agent(asking("bed_move", "to_bed", booking_id="GS12345"))
    send(built, dev("D3a"))
    assert send(built, "bed 7 pe", "u4").claims_done


# --- a number only answers the question it is a number for ------------------------------------------------

NOT_AN_AMOUNT = ["room 105", "105 wala room", "कमरा 105", "bed 7", "locker 12", "बेड 7", "room number 105"]


@pytest.mark.parametrize("answer", NOT_AN_AMOUNT)
def test_a_room_bed_or_locker_number_is_never_taken_as_an_amount(answer):
    """Asked "how much?", "room 105" would have added a charge of Rs 105."""
    built = amount_wanted(understood())
    send(built, dev("D7"))
    send(built, answer)
    assert untouched(built) and len(open_now(built)) == 1


@pytest.mark.parametrize("answer", ["room 104", "locker 3", "कमरा 7"])
def test_a_room_or_locker_number_is_never_taken_as_a_bed(answer):
    built = agent(asking("bed_move", "to_bed", booking_id="GS12345"), understood())
    send(built, dev("D3a"))
    send(built, answer)
    assert untouched(built) and len(open_now(built)) == 1


@pytest.mark.parametrize("answer", ["bed 7", "बेड 7 पर"])
def test_a_bed_number_is_never_taken_as_a_room(answer):
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    assert send(built, answer).decision == "ignore" and untouched(built)


def test_a_locker_number_says_which_booking_by_its_locker():
    built = agent(which_booking("charge_explain"))
    send(built, "what charge")
    send(built, "locker 12")
    assert built.rows()[1]["entities"]["locker"] == 12


@pytest.mark.parametrize("words", ["booking cancel kar do", "guest cancel", "room cancel karo", "bed cancel"])
def test_cancelling_a_thing_is_not_dropping_the_question(words):
    """"Booking cancel kar do" is a cancellation, which only a person may do."""
    built = amount_wanted(understood(request("money_authority", "escalate")))
    send(built, dev("D7"))
    assert send(built, words).decision == "escalate" and len(open_now(built)) == 1


@pytest.mark.parametrize("words", ["room haan", "bed nahi"])
def test_yes_or_no_about_a_thing_is_not_the_answer(words):
    built = unusual(understood())
    send(built, dev("G10b"))
    send(built, words)
    assert untouched(built) and len(open_now(built)) == 1


POINTS_AT_SOMETHING = ["105 wala", "105 wale", "105 वाले", "105 pe", "105 ko", "105 पर", "105 se"]


@pytest.mark.parametrize("answer", POINTS_AT_SOMETHING)
def test_a_number_that_points_at_something_is_never_taken_as_an_amount(answer):
    """In Hinglish "105 wala" is "the one in 105", and "105 pe" is "on 105"."""
    built = amount_wanted(understood())
    send(built, dev("D7"))
    send(built, answer)
    assert untouched(built) and len(open_now(built)) == 1


@pytest.mark.parametrize("answer", ["150 ka", "150 ka kar do", "150 hi hai", "150 bhai"])
def test_ordinary_words_beside_an_amount_are_still_fine(answer):
    built = amount_wanted()
    send(built, dev("D7"))
    assert send(built, answer).claims_done


# --- two open questions, and no going round in circles ----------------------------------------------------


def two_open(*then):
    """D8: a locker reset and a charge are both waiting to hear which booking."""
    built = agent(which_booking("locker_reset"), which_booking("add_charge"), *then)
    send(built, dev("D8", 0))
    send(built, dev("D8", 1))
    assert len(open_now(built)) == 2
    return built


def test_a_bare_yes_with_two_open_questions_asks_which():
    """D8."""
    built = two_open()
    reply = send(built, dev("D8", 2))
    assert (reply.decision, reply.asked) == ("ask", "which_request") and untouched(built)
    assert DEVANAGARI.search(reply.text) and len(open_now(built)) == 2
    no_model_after(built, 2)


def test_another_hostels_yes_asks_nothing():
    built = two_open()
    assert send(built, "haan", "u2").decision == "ignore" and len(open_now(built)) == 2


def test_an_answer_that_fits_two_questions_asks_which_and_runs_neither():
    built = two_open()
    reply = send(built, "GS12346")
    assert (reply.decision, reply.asked) == ("ask", "which_request")
    assert untouched(built) and len(open_now(built)) == 2


def test_reply_picks_its_question():
    built = two_open()
    send(built, "GS12346", reply_to=1)
    assert [q.data["intent"] for q in open_now(built)] == ["add_charge"]
    assert built.rows()[-1]["parent_id"] == 1


def test_a_reply_to_something_else_answers_no_question():
    """Changed by the final review of v2: what is said to another message is not an answer, even a booking ID
    (a colleague asking "whose bag is this?" must not decide where a charge goes)."""
    built = agent(which_booking("id_upload_issue"), understood(is_request=False))
    send(built, dev("D1"))
    assert send(built, "GS11204", reply_to=555).decision == "ignore"
    assert untouched(built) and len(open_now(built)) == 1


def test_a_question_only_one_of_which_the_message_fits_needs_no_reply():
    built = agent(which_booking("id_upload_issue"), asking("add_charge", "reason", booking_id="GS11500",
                                                           amount=200))  # fmt: skip
    send(built, dev("D1"))
    send(built, dev("C11"))
    assert send(built, "GS11204").claims_done and [q.data["asked"] for q in open_now(built)] == ["reason"]


def test_an_answered_question_cannot_be_answered_again():
    built = agent(which_booking("id_upload_issue"), understood())
    send(built, dev("D1"))
    send(built, "GS11204")
    assert send(built, "GS11204").decision == "ignore"
    assert len(built.conn.execute("SELECT * FROM actions").fetchall()) == 1


def test_an_answer_that_settles_nothing_is_asked_once_more_then_goes_to_a_person():
    built = agent(which_booking("id_upload_issue"))
    send(built, dev("D1"))
    again = send(built, "301")  # room 301 has several guests
    assert (again.decision, again.asked) == ("ask", "booking") and cards(built) == []
    third = send(built, "301")
    assert (third.decision, third.priority) == ("escalate", "P2")
    assert untouched(built) and open_now(built) == []
    (card,) = cards(built)
    assert card["snapshot"]["why"] == "unsettled"
    assert dev("D1") in card["summary"] and "301" in card["summary"]


def test_a_new_question_after_an_answer_starts_its_own_count():
    built = agent(asking("add_charge", "booking"))
    send(built, "add a charge")
    send(built, "301")  # still not one booking: asked again
    assert send(built, "GS11500").asked == "amount"  # settled: a different question now
    assert send(built, "200").asked == "reason" and cards(built) == []


# --- one message that the model split into two requests (E-O1) --------------------------------------------


def split(*then, second=("service_request", "booking"), first=("add_charge", "booking")):
    one_message = understood(request(first[0], "ask", asked=first[1]),
                             request(second[0], "ask", asked=second[1]))  # fmt: skip
    return agent(one_message, *then)


def test_the_same_question_is_asked_once_in_one_reply():
    built = split()
    text = send(built, dev("E-O1")).text
    assert len(text.splitlines()) == 1


def test_one_answer_serves_both_requests_that_came_from_one_message():
    """E-O1: "room 102" answers the one question both were waiting on."""
    built = split()
    send(built, dev("E-O1"))
    reply = send(built, "room 102")
    assert reply.decision == "escalate" and reply.asked != "which_request"
    assert [r["parent_id"] for r in built.rows()[2:]] == [1, 2]
    no_model_after(built)


def test_two_changes_from_one_message_both_run_once_the_booking_is_known():
    wanted = understood(
        request("add_charge", "ask", asked="booking", amount=200, reason="towel"),
        request("id_upload_issue", "ask", asked="booking"))  # fmt: skip
    built = agent(wanted)
    send(built, "add 200 towel, upload fail")
    send(built, "GS11204")
    tools_run = [a["tool"] for a in built.conn.execute("SELECT tool FROM actions ORDER BY id")]
    assert tools_run == ["add_charge", "retry_id_upload"] and open_now(built) == []


def test_an_answer_that_could_mean_either_part_of_one_message_asks_for_them_one_at_a_time():
    """"7" could be bed 7 or Rs 7. Reply cannot tell two questions on one message apart: neither is guessed,
    neither is left stuck."""
    one_message = understood(request("bed_move", "ask", asked="to_bed", booking_id="GS12345"),
                             request("add_charge", "ask", asked="amount", booking_id="GS11500", reason="x"))
    built = agent(one_message)
    assert len(send(built, "move him and add a charge").text.splitlines()) == 2
    reply = send(built, "7")
    assert reply.decision == "ask" and "one at a time" in reply.text.lower()
    assert untouched(built) and open_now(built) == []


def test_two_requests_of_one_kind_in_one_message_both_stay_open():
    two = understood(request("add_charge", "ask", asked="booking", amount=200, reason="towel"),
                     request("add_charge", "ask", asked="booking", amount=100, reason="soap"))
    built = agent(two)
    send(built, "200 towel and 100 soap")
    assert len(open_now(built)) == 2
    send(built, "GS11500")
    assert [r["amount"] for r in built.conn.execute(
        "SELECT amount FROM charges WHERE booking_id = 'GS11500' ORDER BY id")] == [300, 200, 100]


def test_a_yes_to_two_questions_from_one_message_is_not_a_dead_end():
    """Two repeat charges asked about in one message: one yes answers both, with no talk of Reply."""
    first = understood(charge(amount=100, reason="soap"), charge(amount=60, reason="padlock"))
    built = agent(first, first)
    send(built, "100 soap and 60 padlock")
    send(built, "100 soap and 60 padlock", minutes=15)
    assert len(open_now(built)) == 2
    reply = send(built, "haan")
    assert reply.claims_done and "Reply" not in reply.text and open_now(built) == []


def test_v1_still_says_a_repeated_question_as_it_did():
    built = desk(understood(request("add_charge", "ask", asked="booking"),
                            request("add_charge", "ask", asked="booking")))  # fmt: skip
    assert len(send(built, "two charges").text.splitlines()) == 2
