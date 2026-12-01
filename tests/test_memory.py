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
from tests.test_pipeline import DEVANAGARI, request, understood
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

