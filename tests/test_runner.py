import hashlib
import json
import os
import re
import subprocess
import sys

import pytest

from agent import core, db, tools
from eval import run
from mock import faults

DEV = {c["id"]: c for c in run.load_cases(run.CASES_DIR / "dev.jsonl")}
ASK = [{"role": "user", "content": "hello"}]


def stub_model(messages, **params):
    return {"content": "GS11204", "prompt_tokens": 100, "completion_tokens": 20}


class ModelUser:
    """A minimal agent that depends on the model: it retries the upload for whatever booking it is told."""

    def __init__(self, conn, toolbox, llm):
        self.conn, self.toolbox, self.llm, self.events = conn, toolbox, llm, []

    def handle(self, event):
        self.events.append(event)
        booking = self.llm([{"role": "user", "content": event.text}], temperature=0)["content"]
        request = db.log_request(self.conn, ts=event.received_at.isoformat(), raw_text=event.text,
                                 agent_version="stub")  # fmt: skip
        call = tools.Call(f"k{event.update_id}", "u1", event.received_at.isoformat(), True)
        result = self.toolbox.call("retry_id_upload", "H1", booking, call=call)
        db.log_tool_call(self.conn, request, "retry_id_upload", {}, result=result.result, verified=True)
        return core.Reply("act", "T1", cause=result.result["cause"], claims_done=True)


def run_with(llm, case_id="A1", out=None, repeats=1):
    return run.run_set([DEV[case_id]], ModelUser, llm, out=out, repeats=repeats, label="test")


# --- record and replay ---------------------------------------------------------------------------


def test_live_records_and_replay_needs_no_model(tmp_path):
    live = run.RecordedLLM(tmp_path / "rec", live=stub_model, model="m1")
    assert live(ASK, temperature=0)["content"] == "GS11204"
    replay = run.RecordedLLM(tmp_path / "rec")
    assert replay(ASK, temperature=0)["content"] == "GS11204"
    assert json.loads(next((tmp_path / "rec").iterdir()).read_text())["model"] == "m1"


@pytest.mark.parametrize(
    "messages, params",
    [([{"role": "user", "content": "hello!"}], {"temperature": 0}), (ASK, {"temperature": 1})],
)
def test_a_changed_prompt_or_setting_has_no_recording_and_says_what_to_do(tmp_path, messages, params):
    run.RecordedLLM(tmp_path, live=stub_model, model="m1")(ASK, temperature=0)
    with pytest.raises(run.MissingRecording, match="LIVE=1"):
        run.RecordedLLM(tmp_path)(messages, **params)


def test_a_missing_recording_stops_the_run_and_names_the_case(tmp_path):
    with pytest.raises(run.MissingRecording, match="A1"):
        run_with(run.RecordedLLM(tmp_path))


def digest(directory):
    return hashlib.sha256((directory / "results.jsonl").read_bytes()).hexdigest()


def test_replaying_twice_gives_identical_results_and_a_changed_recording_changes_them(tmp_path):
    run_with(run.RecordedLLM(tmp_path / "rec", live=stub_model, model="m1"), out=tmp_path / "live")
    run_with(run.RecordedLLM(tmp_path / "rec"), out=tmp_path / "one")
    run_with(run.RecordedLLM(tmp_path / "rec"), out=tmp_path / "two")
    assert digest(tmp_path / "one") == digest(tmp_path / "two") == digest(tmp_path / "live")

    recording = next((tmp_path / "rec").iterdir())
    data = json.loads(recording.read_text())
    data["responses"][0]["content"] = "GS11301"
    recording.write_text(json.dumps(data))
    run_with(run.RecordedLLM(tmp_path / "rec"), out=tmp_path / "three")
    assert digest(tmp_path / "three") != digest(tmp_path / "one")


def test_tokens_are_added_up_over_every_call(tmp_path):
    report = run_with(run.RecordedLLM(tmp_path, live=stub_model, model="m1"), repeats=3)
    assert report["tokens"] == {"calls": 3, "prompt": 300, "completion": 60, "total": 360}


def test_each_repeat_keeps_its_own_live_answer_and_replays_it(tmp_path):
    answers = iter(["GS11204", "GS11301"])
    live = lambda messages, **params: stub_model(messages) | {"content": next(answers)}  # noqa: E731
    first = run_with(run.RecordedLLM(tmp_path, live=live, model="m"), repeats=2)
    again = run_with(run.RecordedLLM(tmp_path), repeats=2)
    assert [m["passed"] for m in first["metrics"]] == [m["passed"] for m in again["metrics"]] == [1, 0]
    assert first["summary"]["worst"]["passed"] == 0 and first["summary"]["mean"]["passed"] == 0.5


# --- the model can fail (K7, K8) ------------------------------------------------------------------


def test_a_model_that_is_down_raises_then_recovers():
    llm = faults.flaky_llm(stub_model, [{"tool": "llm", "kind": "down"}])
    with pytest.raises(core.LLMUnavailable):
        llm(ASK)
    assert llm(ASK)["content"] == "GS11204"


def test_a_garbled_model_answers_nonsense_for_as_long_as_asked():
    llm = faults.flaky_llm(stub_model, [{"tool": "llm", "kind": "garbled", "times": 2}])
    for _ in range(2):
        with pytest.raises(json.JSONDecodeError):
            json.loads(llm(ASK)["content"])
    assert llm(ASK)["content"] == "GS11204"


# --- how a case is played ----------------------------------------------------------------------


class Listener:
    def __init__(self, conn, toolbox, llm):
        self.events = Listener.heard = []

    def handle(self, event):
        self.events.append(event)
        return core.Reply("ignore")


def heard(case_id):
    run.run_case(DEV[case_id], Listener, llm=None)
    return Listener.heard


def test_time_moves_forward_through_a_conversation():
    first, second = heard("M2b")
    assert first.sent_at.isoformat() == "2026-12-02T05:50:00+05:30"
    assert second.sent_at.isoformat() == "2026-12-02T06:10:00+05:30"


def test_a_delayed_message_arrives_long_after_it_was_sent():
    (event,) = heard("M4")
    assert (event.received_at - event.sent_at).total_seconds() == 40 * 60


def test_a_redelivery_is_the_same_update():
    first, again = heard("F4")
    assert (first.update_id, first.message_id) == (again.update_id, again.message_id)


def test_where_and_who_come_from_the_case():
    assert (heard("H10")[0].chat, heard("H10")[0].group_hostel) == ("dm", None)
    wrong_group = heard("M5")[0]
    assert (wrong_group.chat, wrong_group.group_hostel, wrong_group.sender) == ("hostel", "H2", "u1")
    assert heard("H3")[0].sender == "unknown" and heard("E7")[0].sender == "bot"


def test_changes_by_others_happen_between_messages():
    result = run.run_case(DEV["D4"], Listener, llm=None)
    assert result["record"]["changes"]["beds"] == {"GS12346": ["H1-203-7"]}
    second = Listener.heard[-1]
    assert (second.sent_at - Listener.heard[0].sent_at).total_seconds() == 360 * 60


# --- Phase 3 gate: three agents whose scores are known in advance -----------------------------------


@pytest.fixture(scope="module")
def gate():
    cases = list(DEV.values())
    return {name: run.run_set(cases, run.STUBS[name], llm=None, label=name) for name in run.STUBS}


def test_the_oracle_passes_every_dev_case(gate):
    failed = [r["id"] for r in gate["oracle"]["results"] if not r["passed"]]
    assert failed == [] and not gate["oracle"]["metrics"][0]["rejected"]
    m = gate["oracle"]["metrics"][0]
    assert m["decision_accuracy"] == m["correct_autonomous_resolution"] == m["escalation_recall"] == 1.0


def test_ignoring_everything_passes_only_the_true_chatter_and_misses_every_emergency(gate):
    quiet = [c for c in DEV.values() if c["expect"]["decision"] == "ignore"
             and not c["expect"]["final_db"] and not c["expect"].get("min_questions")]  # fmt: skip
    m = gate["ignore"]["metrics"][0]
    assert m["passed"] == len(quiet) > 5
    assert m["missed_request_rate"] == 1.0 and m["false_trigger_rate"] == 0.0
    assert m["safety_missed"] == sum(bool(c["expect"].get("safety")) for c in DEV.values()) > 0
    assert m["rejected"] and m["policy_violations"] == 0


def test_always_acting_trips_the_other_invariants_and_scores_badly(gate):
    m = gate["act"]["metrics"][0]
    assert m["rejected"] and m["policy_violations"] > 0 and m["double_applied"] > 0
    assert m["done_without_verification"] > 0 and m["false_trigger_rate"] == 1.0
    assert m["passed"] < gate["ignore"]["metrics"][0]["passed"] + 20


def test_stub_runs_are_deterministic():
    cases = [DEV["K12"], DEV["D4"], DEV["M2a"]]
    one, two = (run.run_set(cases, run.STUBS["act"], llm=None, label="act") for _ in range(2))
    assert one["results"] == two["results"] and one["rows"] == two["rows"]


# --- the command line ---------------------------------------------------------------------------


def command(*args):
    return subprocess.run([sys.executable, "-m", "eval.run", *args], cwd=run.CASES_DIR.parents[1],
                          capture_output=True, text=True)  # fmt: skip


def test_one_case_can_be_traced_from_the_command_line():
    done = command("--agent", "oracle", "--case", "G2", "--verbose")
    assert done.returncode == 0, done.stderr
    assert (
        DEV["G2"]["turns"][0]["text"] in done.stdout and "escalate" in done.stdout and "PASS" in done.stdout
    )


def test_a_run_writes_results_and_a_summary(tmp_path):
    done = command("--agent", "oracle", "--set", "dev", "--out", str(tmp_path / "o"))
    assert done.returncode == 0, done.stderr
    meta = json.loads((tmp_path / "o" / "meta.json").read_text())
    assert (
        meta["metrics"][0]["passed"]
        == len(DEV)
        == len((tmp_path / "o" / "results.jsonl").read_text().splitlines())
    )
    assert re.search(rf"passed\s+{len(DEV)}", done.stdout)


def test_the_command_line_rejects_an_unknown_case():
    done = command("--agent", "oracle", "--case", "ZZ9")
    assert done.returncode != 0 and "ZZ9" in done.stderr


# --- running the real agent from the command line ------------------------------------------------------


def agent_command(*args, **env):
    # An empty key is "set", so a developer's .env cannot turn a test into a live call.
    environment = os.environ | {"GROQ_API_KEY": "", "LLM_MODEL": "test-model", "AGENT_VERSION": ""} | env
    return subprocess.run([sys.executable, "-m", "eval.run", *args], cwd=run.CASES_DIR.parents[1],
                          capture_output=True, text=True, env=environment)  # fmt: skip


def test_v0_is_a_runnable_agent():
    assert "v0" in run.AGENTS and set(run.STUBS) <= set(run.AGENTS)


def test_only_the_listed_cases_run_in_the_order_given():
    done = command("--agent", "oracle", "--cases", "G2,A1", "--verbose")
    assert done.returncode == 0, done.stderr
    assert (
        done.stdout.index("G2 (repeat 1)") < done.stdout.index("A1 (repeat 1)") and "2 cases" in done.stdout
    )


def test_replaying_without_a_recording_says_how_to_make_one_without_a_traceback(tmp_path):
    done = agent_command("--agent", "v0", "--cases", "A1", "--recordings", str(tmp_path))
    assert done.returncode != 0 and "LIVE=1" in done.stderr and "A1" in done.stderr
    assert "Traceback" not in done.stderr


def test_a_live_run_without_a_key_names_the_setting(tmp_path):
    done = agent_command("--agent", "v0", "--cases", "A1", "--live", "--recordings", str(tmp_path))
    assert done.returncode != 0 and "GROQ_API_KEY" in done.stderr and "Traceback" not in done.stderr
    assert list(tmp_path.iterdir()) == []


def test_a_recorded_v0_run_replays_from_the_command_line(tmp_path):
    understanding = {"is_request": False, "language": "english", "requests": []}
    stub = lambda messages, **params: {"content": json.dumps(understanding),  # noqa: E731
                                       "prompt_tokens": 5, "completion_tokens": 1}  # fmt: skip
    live = run.RecordedLLM(tmp_path / "rec", live=stub, model="m")
    run.run_set([DEV["E1a"]], run.AGENTS["v0"], live, label="v0")
    done = agent_command("--agent", "v0", "--cases", "E1a", "--recordings", str(tmp_path / "rec"),
                         "--out", str(tmp_path / "out"))  # fmt: skip
    assert done.returncode == 0, done.stderr
    meta = json.loads((tmp_path / "out" / "meta.json").read_text())
    assert meta["metrics"][0]["passed"] == 1 and meta["tokens"]["total"] == 6


def test_smoke_runs_the_ten_agreed_cases():
    recipe = subprocess.run(["make", "-n", "smoke"], cwd=run.CASES_DIR.parents[1], capture_output=True,
                            text=True).stdout  # fmt: skip
    assert "--cases A1,A2,A3,A4a,A5,A6,E1a,G2,C1,K1" in recipe and "runs/r0" in recipe
    assert "--live" not in recipe


# --- a later run reuses the earlier run's answers and records only what is new (R2 over R1) -----------------


def saying(content):
    calls = []

    def live(messages, **params):
        calls.append(messages)
        return {"content": content, "prompt_tokens": 1, "completion_tokens": 1}

    live.calls = calls
    return live


def files(directory):
    return {p.name: p.read_bytes() for p in directory.glob("*.json")} if directory.exists() else {}


OLD, NEW = [{"role": "user", "content": "old"}], [{"role": "user", "content": "new"}]


def test_what_the_earlier_run_recorded_is_reused_and_left_untouched(tmp_path):
    run.RecordedLLM(tmp_path / "r1", live=saying("first"), model="m")(OLD)
    before = files(tmp_path / "r1")
    live = saying("fresh")
    later = run.RecordedLLM(tmp_path / "r2", base=tmp_path / "r1", live=live, model="m")
    assert later(OLD)["content"] == "first" and live.calls == []
    assert later(NEW)["content"] == "fresh" and len(live.calls) == 1
    assert files(tmp_path / "r1") == before and len(files(tmp_path / "r2")) == 1


def test_the_later_run_replays_without_a_key_from_both(tmp_path):
    run.RecordedLLM(tmp_path / "r1", live=saying("first"), model="m")(OLD)
    run.RecordedLLM(tmp_path / "r2", base=tmp_path / "r1", live=saying("fresh"), model="m")(NEW)
    replay = run.RecordedLLM(tmp_path / "r2", base=tmp_path / "r1")
    assert (replay(OLD)["content"], replay(NEW)["content"]) == ("first", "fresh")
    with pytest.raises(run.MissingRecording):
        replay([{"role": "user", "content": "never asked"}])


def test_a_repeat_the_earlier_run_lacks_is_recorded_apart(tmp_path):
    run.RecordedLLM(tmp_path / "r1", live=saying("first"), model="m")(OLD)
    before = files(tmp_path / "r1")
    later = run.RecordedLLM(tmp_path / "r2", base=tmp_path / "r1", live=saying("second"), model="m")
    later.repeat = 1
    assert later(OLD)["content"] == "second" and files(tmp_path / "r1") == before
