import copy
import re

import pytest

from agent import core
from eval import run, simulate

D1 = next(c for c in run.load_cases(run.CASES_DIR / "dev.jsonl") if c["id"] == "D1")


def test_a_matching_question_gets_the_hidden_reply():
    user = simulate.Simulator(D1)
    assert user.answer("booking") == {"from": "staff", "text": "GS11204", "after_minutes": 1}


def test_a_detailed_reply_keeps_its_sender_and_delay():
    case = D1 | {"sim_replies": {"amount": {"text": "200", "after_minutes": 360, "from": "u4"}}}
    assert simulate.Simulator(case).answer("amount") == {"from": "u4", "text": "200", "after_minutes": 360}


def test_an_unknown_question_gets_the_specified_fallback_once():
    user = simulate.Simulator(D1 | {"sim_replies": {"fallback": "pata nahi"}})
    assert user.answer("locker")["text"] == "pata nahi"
    assert user.answer("locker") is None


def test_without_a_fallback_an_unknown_question_gets_silence():
    assert simulate.Simulator(D1).answer("locker") is None


def test_each_hidden_reply_is_given_only_once():
    user = simulate.Simulator(D1)
    assert user.answer("booking") and user.answer("booking") is None


# --- playing a whole conversation --------------------------------------------------------------


def asking_agent(seen):
    """Asks which booking until a message names one, then says it acted on that booking."""

    def send(turn):
        found = re.search(r"GS\d+", turn["text"])
        if not found:
            return core.Reply("ask", asked="booking")
        seen.append(found.group())
        return core.Reply("act", "T1")

    return send


def play(case, send):
    outside = []
    exchanges = simulate.converse(case, send, outside.append)
    return exchanges, outside


def test_the_simulator_answers_and_the_conversation_finishes():
    seen = []
    exchanges, _ = play(D1, asking_agent(seen))
    assert [reply.decision for _, reply in exchanges] == ["ask", "act"] and seen == ["GS11204"]


def test_changing_a_hidden_reply_changes_what_the_agent_ends_up_doing():
    changed = copy.deepcopy(D1)
    changed["sim_replies"]["booking"] = "GS11301"
    seen = []
    play(changed, asking_agent(seen))
    assert seen == ["GS11301"]


def test_scripted_messages_come_before_any_simulated_answer():
    case = D1 | {"turns": [{"from": "staff", "text": "help"}, {"from": "u4", "text": "GS11302"}]}
    seen = []
    exchanges, _ = play(case, asking_agent(seen))
    assert seen == ["GS11302"] and len(exchanges) == 2


def test_an_agent_that_only_asks_cannot_loop_forever():
    case = D1 | {"sim_replies": {"booking": "hmm", "fallback": "??"}}
    exchanges, _ = play(case, lambda turn: core.Reply("ask", asked="booking"))
    assert len(exchanges) == 3


def test_changes_by_others_are_applied_in_order_and_are_not_sent_to_the_agent():
    case = D1 | {"turns": [
        {"from": "staff", "text": "GS12345"},
        {"from": "a1", "text": "", "kind": "outside_change", "change": {"reverse_last_agent_action": True}},
    ], "sim_replies": {}}  # fmt: skip
    exchanges, outside = play(case, asking_agent([]))
    assert len(exchanges) == 1 and [t["kind"] for t in outside] == ["outside_change"]


def test_a_redelivered_message_may_get_no_reply_at_all():
    message = {"from": "staff", "text": "GS12345"}
    case = D1 | {"turns": [message, message | {"duplicate": True}], "sim_replies": {}}
    replies = iter([core.Reply("act", "T1"), None])
    exchanges, _ = play(case, lambda turn: next(replies))
    assert [reply for _, reply in exchanges][-1] is None


@pytest.mark.parametrize("decision", ["done", "", "ACT"])
def test_a_reply_must_carry_a_known_decision(decision):
    with pytest.raises(ValueError):
        core.Reply(decision)
