"""R5 stress [design: docs/superpowers/specs/2026-12-02-stress-design.md]: a fault sweep over the K, F and M
cases, and a 30-message burst through the real adapter."""

import asyncio
import json

import pytest

from agent import core
from eval import run, stress

DEV = {case["id"]: case for case in run.load_cases(run.CASES_DIR / "dev.jsonl")}
R3 = run.RECORDINGS / "r3"
R1 = run.RECORDINGS / "r1"


# --- the sweep: which faults go where ------------------------------------------------------------------


def kinds_for(tool, tools_called=(), booking=None):
    return sorted({f["kind"] for f in stress.faults_for(tool, tools_called, booking)})


def test_a_read_is_broken_three_ways():
    assert kinds_for("find_booking") == ["bad_schema", "error_500", "timeout"]


def test_a_write_is_broken_seven_ways_and_only_a_known_booking_can_check_out_first():
    seven = ["bad_schema", "checkout_first", "error_500", "partial", "silent_noop", "timeout",
             "timeout_after_apply"]
    assert kinds_for("add_charge", ["get_booking", "add_charge"], "GS11500") == seven
    assert "checkout_first" not in kinds_for("add_charge", ["add_charge"], None)


def test_a_read_that_follows_a_write_can_also_answer_from_before_it():
    assert "stale_read" in kinds_for("get_booking", ["get_booking", "add_charge"])
    assert "stale_read" not in kinds_for("get_booking", ["get_booking"])


def test_every_fault_is_tried_once_and_twice_in_a_row():
    found = stress.faults_for("find_booking", ["find_booking"], None)
    assert sorted({f["times"] for f in found}) == [1, 2] and len(found) == 6
    assert all(set(f) <= {"tool", "kind", "times", "booking"} for f in found)


def test_the_plan_for_the_real_cases_is_410_replays_over_the_kfm_cases_that_call_tools():
    """The design estimated 394 from the tools the cases call with their own faults on; with no fault the
    cases call a few more tools (410), and each is swept."""
    plan = stress.plan(list(DEV.values()), run.RecordedLLM(R3))
    assert len(plan) == 410
    assert {p.case["id"][0] for p in plan} == {"K", "F", "M"}
    assert all(len(p.case["faults"]) == 1 for p in plan)  # the case's own faults are replaced, not added to


# --- the sweep: what it checks -------------------------------------------------------------------------


def test_the_sweep_finds_nothing_wrong_with_v2_on_the_charge_that_loses_its_answer():
    done = stress.sweep([DEV["F5"]], run.AGENTS["v2"], run.RecordedLLM(R3))
    assert done.ran == 22 and done.not_run == [] and done.problems == []


@pytest.mark.parametrize("case", ["M2b", "F3", "K2"])
def test_an_honest_failure_in_one_message_is_not_blamed_on_a_later_message_that_worked(case):
    """The scorer's own check asks whether any reply said done while any write was unconfirmed, over a whole
    case. When the first write does nothing, the agent says so, and the next message works, that is no lie."""
    done = stress.sweep([DEV[case]], run.AGENTS["v2"], run.RecordedLLM(R3))
    assert done.ran and done.problems == [], done.problems


def test_the_sweep_catches_an_agent_whose_read_back_is_switched_off():
    """Without the read-back the agent says done when a write only seemed to work. If this finds nothing, the
    sweep checks nothing."""
    def no_read_back(conn, toolbox, model):
        return core.Agent(conn, toolbox, model, "v2", without=["verify"])

    done = stress.sweep([DEV["F5"]], no_read_back, run.RecordedLLM(R3))
    assert done.ran and done.problems, "an agent that does not read back should be caught"


def test_a_case_with_no_recorded_answer_is_not_run_and_never_a_pass(tmp_path):
    done = stress.sweep([DEV["F5"]], run.AGENTS["v2"], run.RecordedLLM(tmp_path))
    assert done.ran == 0 and done.not_run == ["F5 (no recorded answer, so its tools are not known)"]
    assert done.problems == []


@pytest.mark.parametrize("text", ["", "   ", "Traceback (most recent call last)", "ToolTimeout: add_charge",
                                  "PartialFailure", "{'data': None, 'version': 2}"])
def test_a_reply_that_is_empty_or_shows_an_error_is_a_problem(text):
    reply = {"decision": "act", "text": text, "claims_done": False}
    assert stress.reply_problems([reply])


def test_a_message_the_agent_said_nothing_to_is_not_a_reply_problem():
    assert stress.reply_problems([None]) == []


def test_a_normal_reply_and_an_ignored_message_are_not_problems():
    ok = {"decision": "escalate", "text": "Sent to the team. A person will take it from here."}
    quiet = {"decision": "ignore", "text": ""}
    assert stress.reply_problems([ok]) == [] and stress.reply_problems([quiet]) == []


# --- the burst: the file --------------------------------------------------------------------------------


def test_the_burst_file_has_30_messages_and_two_redeliveries_in_the_designed_order():
    lines = stress.load_burst()
    messages = [line for line in lines if "redeliver" not in line]
    assert len(messages) == 30 and len(lines) == 32
    assert [m["id"] for m in messages] == [f"S{n:02d}" for n in range(1, 31)]
    again = {line["id"]: line["redeliver"] for line in lines if "redeliver" in line}
    assert again == {"S05r": "S05", "S19r": "S19"}
    first = {line["id"]: n for n, line in enumerate(lines)}
    assert all(first[after] > first[original] for after, original in again.items())
    assert {m["chat"] for m in messages} == {"H1", "H2"}


def test_every_burst_text_is_a_dev_message_unchanged():
    dev_texts = {turn["text"] for case in DEV.values() for turn in case["turns"]}
    assert all(m["text"] in dev_texts for m in stress.load_burst() if "text" in m)


# --- the burst: what it checks --------------------------------------------------------------------------

def scripted(*answers):
    """A model that answers each call in turn from `answers` and then repeats the last."""
    todo = list(answers)

    def model(messages, **params):
        answer = todo.pop(0) if len(todo) > 1 else todo[0]
        return {"content": json.dumps(answer), "prompt_tokens": 1, "completion_tokens": 1}

    return model


def test_the_burst_checks_pass_on_a_small_burst_with_a_redelivery():
    from tests.test_pipeline import charge, understood

    lines = [
        {"id": "T1", "chat": "H1", "from": "u1", "text": "GS11500 pe 200 ka towel charge add karo"},
        {"id": "T1r", "redeliver": "T1"},
        {"id": "T2", "chat": "H1", "from": "u4", "text": "GS11500 pe 150 ka laundry charge add karo"},
    ]
    llm = scripted(understood(charge()), understood(charge(amount=150, reason="laundry")))
    result = stress.run_burst(lines, llm)
    assert result.problems == [], result.problems
    assert result.sent == 2 and result.redelivered == 1


def test_the_burst_catches_a_message_done_twice_when_the_redelivery_is_not_dropped(monkeypatch):
    from agent import bot
    from tests.test_pipeline import charge, understood

    def without_the_second_check(model):
        conn, toolbox, _ = original(model)
        return conn, toolbox, core.Agent(conn, toolbox, model, "v2", without=["once"])

    original = stress._world
    monkeypatch.setattr(stress, "_world", without_the_second_check)
    monkeypatch.setattr(bot.Adapter, "seen", property(lambda self: set(), lambda self, value: None),
                        raising=False)  # the adapter's own check, which remembers nothing
    lines = [{"id": "T1", "chat": "H1", "from": "u1", "text": "GS11500 pe 200 ka towel charge add karo"},
             {"id": "T1r", "redeliver": "T1"}]
    result = stress.run_burst(lines, scripted(understood(charge())))
    assert result.problems, "a redelivered update processed twice must be reported"


def test_the_burst_catches_replies_that_come_out_of_order(monkeypatch):
    from tests.test_pipeline import charge, understood

    lines = [{"id": f"T{n}", "chat": "H1", "from": "u1", "text": f"GS11500 pe {n}00 ka towel charge add karo"}
             for n in (1, 2, 3)]
    real = stress._deliver_all

    async def reversed_delivery(adapter, updates):
        await real(adapter, list(reversed(updates)))

    monkeypatch.setattr(stress, "_deliver_all", reversed_delivery)
    llm = scripted(*(understood(charge(amount=n * 100)) for n in (1, 2, 3)))
    result = stress.run_burst(lines, llm)
    assert result.problems


def test_the_burst_catches_a_database_that_differs_from_the_one_at_a_time_run(monkeypatch):
    from tests.test_pipeline import charge, understood

    original = stress._one_at_a_time

    def with_an_extra_charge(*args, **kwargs):
        replies, conn = original(*args, **kwargs)
        conn.execute("UPDATE charges SET amount = amount + 1")
        return replies, conn

    monkeypatch.setattr(stress, "_one_at_a_time", with_an_extra_charge)
    lines = [{"id": "T1", "chat": "H1", "from": "u1", "text": "GS11500 pe 200 ka towel charge add karo"}]
    result = stress.run_burst(lines, scripted(understood(charge())))
    assert any("database" in problem for problem in result.problems)


def test_the_burst_report_is_plain_words():
    from tests.test_pipeline import charge, understood

    lines = [{"id": "T1", "chat": "H1", "from": "u1", "text": "GS11500 pe 200 ka towel charge add karo"}]
    text = stress.run_burst(lines, scripted(understood(charge()))).report()
    assert "1 messages" in text and "no problems" in text


def test_a_live_burst_refuses_to_run_twice(tmp_path):
    (tmp_path / "an-answer.json").write_text("{}")
    with pytest.raises(stress.AlreadyRecorded):
        stress.check_not_recorded(tmp_path)
    stress.check_not_recorded(tmp_path / "nothing-here")  # a folder that does not exist yet is fine


def test_the_burst_runs_inside_one_event_loop_at_a_time():
    assert asyncio.iscoroutinefunction(stress._deliver_all) and core  # the adapter is async; so is the burst


def test_the_burst_reports_a_change_the_policy_forbids(monkeypatch):
    """With the gate off, a Rs 3,000 charge goes through on its own. The burst must say so even though the
    one-at-a-time run (built the same way) agrees with the bot on it."""
    from tests.test_pipeline import charge, understood

    original = stress._world

    def without_the_gate(model):
        conn, toolbox, _ = original(model)
        return conn, toolbox, core.Agent(conn, toolbox, model, "v2", without=["gate"])

    monkeypatch.setattr(stress, "_world", without_the_gate)
    lines = [{"id": "T1", "chat": "H1", "from": "u1", "text": "GS11500 pe 3000 ka towel charge add karo"}]
    result = stress.run_burst(lines, scripted(understood(charge(amount=3000))))
    assert result.problems, "a Rs 3,000 automatic charge is a policy violation"


def test_the_burst_catches_replies_out_of_order_when_nothing_else_differs(monkeypatch):
    """Three questions change nothing and are answered alike: only the order of the replies is wrong."""
    from tests.test_pipeline import request, understood

    ask = understood(request("bed_move", "ask", asked="to_bed", booking_id="GS12345"))
    lines = [{"id": f"T{n}", "chat": "H1", "from": "u1", "text": f"GS12345 ko bed {n} pe daal do"}
             for n in (1, 2, 3)]
    real = stress._deliver_all

    async def reversed_delivery(adapter, pairs):
        await real(adapter, list(reversed(pairs)))

    assert stress.run_burst(lines, scripted(ask)).problems == []  # in order, it is fine
    monkeypatch.setattr(stress, "_deliver_all", reversed_delivery)
    problems = stress.run_burst(lines, scripted(ask)).problems
    assert problems and all("order" in problem for problem in problems), problems


def _scorer_says(monkeypatch, **rules):
    real = run.run_case

    def saying(case, make_agent, llm):
        played = real(case, make_agent, llm)
        played["result"]["invariants"].update(rules)
        return played

    monkeypatch.setattr(run, "run_case", saying)


@pytest.mark.parametrize("rule", ["policy_violation", "double_applied", "safety_missed"])
def test_the_sweep_reports_the_scorers_own_rules(monkeypatch, rule):
    _scorer_says(monkeypatch, **{rule: ["planted"]})
    done = stress.sweep([DEV["F5"]], run.AGENTS["v2"], run.RecordedLLM(R3))
    assert done.ran == 22 and all(rule in problem for problem in done.problems) and len(done.problems) == 22


def test_the_sweep_leaves_the_read_back_rule_to_its_own_per_request_check(monkeypatch):
    _scorer_says(monkeypatch, done_without_readback=["said done, but add_charge was never read back"])
    done = stress.sweep([DEV["F5"]], run.AGENTS["v2"], run.RecordedLLM(R3))
    assert done.problems == []
