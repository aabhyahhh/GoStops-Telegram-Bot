"""Found by the 29 Nov re-verification: things no earlier test tried."""

import ast
import inspect
import json
import re
import subprocess
import sys
from types import SimpleNamespace

import httpx2
import openai
import pytest

from agent import core, replies, tools
from eval import run
from tests.test_pipeline import DEVANAGARI, Desk, charge, request, understood

DEV = {c["id"]: c for c in run.load_cases(run.CASES_DIR / "dev.jsonl")}
INTERNAL_NAME = re.compile(r"\b(?:[A-Z][a-z]+(?:[A-Z][a-z]+)+|[a-z]+(?:_[a-z]+)+)\b")


# --- every failure and status has words (replies showed NotFound, WrongHostel, checked_in) -------------


def refusal_codes():
    """Read from the source, so a new refusal without wording fails here."""
    found = set()
    for node in ast.walk(ast.parse(inspect.getsource(tools) + "\n" + inspect.getsource(core))):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == (
            "PreconditionFailed"
        ):
            first = node.args[0]
            if isinstance(first, ast.Constant):
                found.add(first.value)
    dynamic = {"battery_dead", "wrong_assignment", "payment_failed", "payment_processing",
               "payment_pending", "id_pending", "already_checked_in", "booking_closed",
               "booking_pending", "backend_fault"}  # fmt: skip
    return found | dynamic


def error_types():
    return {
        name
        for name, kind in vars(tools).items()
        if isinstance(kind, type)
        and issubclass(kind, tools.ToolError)
        and kind not in (tools.ToolError, tools.PreconditionFailed)
    }


def test_the_code_reader_finds_the_refusals():
    assert {"unassigned", "nothing_to_undo", "bad_amount", "no_hostel", "bed_taken"} <= refusal_codes()


STATUSES = ["pending", "confirmed", "checked_in", "checked_out", "cancelled"]


@pytest.mark.parametrize("code", sorted(refusal_codes() | error_types()) + STATUSES)
def test_every_refusal_error_and_status_has_words_in_all_three_languages(code):
    wording = replies.CAUSES.get(core.FAILURE_CAUSES.get(code, code))
    assert wording and len(wording) == 3 and all(wording), code
    assert DEVANAGARI.search(wording[2])
    assert not any(INTERNAL_NAME.search(text) for text in wording)


@pytest.mark.parametrize("booking, phrase", [("GS99999", "find"), ("GS21051", "another hostel")])
def test_a_mistyped_or_foreign_booking_is_explained_not_named_as_an_error(booking, phrase):
    reply = Desk(understood(charge(booking_id=booking))).say("add 200")
    assert not INTERNAL_NAME.search(reply.text) and phrase in reply.text.lower()


@pytest.mark.parametrize("booking", ["GS12345", "GS11700", "GS20418"])
@pytest.mark.parametrize("tool", ["get_booking", "get_payment_status"])
@pytest.mark.parametrize("language", ["english", "hinglish"])
def test_statuses_are_said_in_words(language, tool, booking):
    wanted = request("charge_explain", "act", [tool], booking_id=booking)
    reply = Desk(understood(wanted, language=language)).say("status?")
    assert not INTERNAL_NAME.search(reply.text), reply.text


# --- model output the program cannot hold (crashed the pipeline) -----------------------------------------


def broken(**entities):
    return json.dumps(understood(charge(**entities)))


UNUSABLE = {
    "nested far too deep": "[" * 100000 + "]" * 100000,
    "Infinity": broken().replace('"confidence": 0.9', '"confidence": Infinity'),
    "NaN": broken().replace('"confidence": 0.9', '"confidence": NaN'),
    "a number too big for the database": broken(amount=10**30),
    "a character that is not valid Unicode": broken(reason="towel \ud800"),
}


@pytest.mark.parametrize("name", UNUSABLE)
def test_an_unusable_answer_is_treated_as_malformed_and_goes_to_a_human(name):
    desk = Desk(UNUSABLE[name], UNUSABLE[name])
    reply = desk.say("add 200 towel")
    assert reply.decision == "escalate" and "malformed_model_output" in desk.rows()[0]["flags"]
    assert desk.charges() == [300]


@pytest.mark.parametrize("name", UNUSABLE)
def test_an_unusable_answer_can_still_be_repaired(name):
    desk = Desk(UNUSABLE[name], understood(charge()))
    assert desk.say("add 200 towel").decision == "act" and desk.charges() == [300, 200]


@pytest.mark.parametrize("name, kwargs", [
    ("reset_locker", {"number": 10**30}), ("find_booking", {"locker": "9" * 30}),
    ("get_booking", {"booking_id": "x\ud800"})])  # fmt: skip
def test_the_toolbox_refuses_values_the_database_cannot_hold(name, kwargs):
    desk = Desk()
    try:
        result = desk.agent.toolbox.call(name, "H1", **kwargs)
    except tools.BadArguments:
        return
    assert result == []


# --- a real outage in a live run must never become a score ------------------------------------------------

QUIET = json.dumps({"is_request": False, "language": "english", "requests": []})


def quiet(messages, **params):
    return {"content": QUIET, "prompt_tokens": 1, "completion_tokens": 1}


def test_a_real_outage_stops_a_live_run_and_writes_no_results(tmp_path):
    calls = []

    def model(messages, **params):
        calls.append(1)
        if len(calls) > 1:
            raise core.LLMUnavailable("still over the rate limit after retrying")
        return quiet(messages)

    live = run.RecordedLLM(tmp_path / "rec", live=model, model="m")
    with pytest.raises(run.LiveRunFailed, match="A1.*rate limit"):
        run.run_set([DEV["E1a"], DEV["A1"]], run.AGENTS["v0"], live, label="x", out=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_an_outage_a_case_asks_for_is_still_played_to_the_agent(tmp_path):
    live = run.RecordedLLM(tmp_path, live=quiet, model="m")
    row = run.run_case(DEV["K8"], run.AGENTS["v0"], live)
    assert "can't read messages" in row["exchanges"][0]["reply"]["text"].lower()
    assert not list(tmp_path.iterdir())  # the injected outage never reached the model, so nothing to record


def test_replay_refuses_more_repeats_than_were_recorded(tmp_path):
    run.run_set([DEV["E1a"]], run.AGENTS["v0"], run.RecordedLLM(tmp_path, live=quiet, model="m"), label="x")
    with pytest.raises(run.MissingRecording, match="1 .*recorded"):
        run.run_set([DEV["E1a"]], run.AGENTS["v0"], run.RecordedLLM(tmp_path), label="x", repeats=3)


# --- Groq refusing the request itself ---


def refusing(kind, status):
    request_ = httpx2.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    error = kind("boom", response=httpx2.Response(status, request=request_), body=None)

    def create(**kwargs):
        raise error

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return core.groq_llm({"GROQ_API_KEY": "k", "LLM_MODEL": "old-model"}, sdk=sdk, sleep=lambda s: None)


@pytest.mark.parametrize(
    "kind, status, setting",
    [(openai.NotFoundError, 404, "LLM_MODEL"), (openai.PermissionDeniedError, 403, "GROQ_API_KEY")],
)
def test_a_retired_model_or_forbidden_key_names_the_setting_to_fix(kind, status, setting):
    with pytest.raises(core.ConfigError, match=setting):
        refusing(kind, status)([])


# --- the command line ---


def command(*args, module="eval.run"):
    return subprocess.run([sys.executable, "-m", module, *args], cwd=run.CASES_DIR.parents[1],
                          capture_output=True, text=True)  # fmt: skip


def test_zero_repeats_is_refused_politely():
    done = command("--agent", "oracle", "--repeat", "0")
    assert done.returncode != 0 and "repeat" in done.stderr and "Traceback" not in done.stderr


def test_spaces_in_the_case_list_are_forgiven():
    done = command("--agent", "oracle", "--cases", "A1, G2 ,K1")
    assert done.returncode == 0 and "3 cases" in done.stdout, done.stderr


def test_comparing_a_run_that_does_not_exist_says_so(tmp_path):
    done = command(str(tmp_path / "nope"), str(tmp_path / "also"), module="eval.compare")
    assert done.returncode != 0 and "nope" in done.stderr and "Traceback" not in done.stderr


def test_a_live_answer_with_invalid_unicode_can_still_be_recorded_and_replayed(tmp_path):
    model = lambda messages, **params: quiet(messages) | {"content": "x\ud800"}  # noqa: E731
    message = [{"role": "user", "content": "hi"}]
    run.RecordedLLM(tmp_path, live=model, model="m")(message)
    assert run.RecordedLLM(tmp_path)(message)["content"] == "x\ud800"
