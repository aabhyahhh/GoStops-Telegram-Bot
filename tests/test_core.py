import json
from types import SimpleNamespace

import httpx2
import openai
import pytest

from agent import core

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["is_request", "language", "count"],
    "properties": {
        "is_request": {"type": "boolean"},
        "language": {"type": "string", "enum": ["english", "hinglish"]},
        "count": {"type": ["integer", "null"]},
    },
}  # fmt: skip
GOOD = {"is_request": True, "language": "english", "count": None}
ENV = {"GROQ_API_KEY": "test-key", "LLM_MODEL": "test-model"}


def answer(content, prompt=10, completion=5):
    return {"content": content, "prompt_tokens": prompt, "completion_tokens": completion}


def scripted(*contents):
    """A model that gives these answers in turn and remembers what it was asked."""
    calls = []

    def llm(messages, **params):
        calls.append({"messages": messages, "params": params})
        return answer(contents[len(calls) - 1])

    llm.calls = calls
    return llm


# --- one structured call, one repair ----------------------------------------------------------------


def ask_model(llm):
    return core.understand(llm, "system text", "user text", SCHEMA)


def test_valid_json_is_parsed_with_exactly_one_call():
    llm = scripted(json.dumps(GOOD))
    assert ask_model(llm) == GOOD and len(llm.calls) == 1


def test_the_call_asks_for_strict_structured_output_at_temperature_zero():
    llm = scripted(json.dumps(GOOD))
    ask_model(llm)
    params = llm.calls[0]["params"]
    assert params["temperature"] == 0
    assert params["response_format"]["json_schema"] == {
        "name": "understanding",
        "strict": True,
        "schema": SCHEMA,
    }
    assert [m["role"] for m in llm.calls[0]["messages"]] == ["system", "user"]


@pytest.mark.parametrize("bad", [
    "not json at all",
    "",
    json.dumps({"is_request": True, "language": "english"}),  # a field is missing
    json.dumps(GOOD | {"language": "french"}),  # not an allowed value
    json.dumps(GOOD | {"count": "two"}),  # wrong type
    json.dumps(GOOD | {"extra": 1}),
    json.dumps(GOOD | {"count": True}),  # a boolean is not a number
    json.dumps([GOOD]),
])  # fmt: skip
def test_a_malformed_answer_gets_one_repair_attempt(bad):
    llm = scripted(bad, json.dumps(GOOD))
    assert ask_model(llm) == GOOD and len(llm.calls) == 2
    repair = llm.calls[1]["messages"]
    assert [m["role"] for m in repair] == ["system", "user", "assistant", "user"]
    assert repair[2]["content"] == bad and "JSON" in repair[3]["content"]


def test_a_second_malformed_answer_is_a_typed_failure_that_keeps_the_raw_text():
    llm = scripted("nope", "still nope")
    with pytest.raises(core.MalformedOutput) as failure:
        ask_model(llm)
    assert failure.value.raw == "still nope" and len(llm.calls) == 2


def test_nested_objects_and_lists_are_checked():
    schema = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                  "required": ["n"], "properties": {"n": {"type": "integer"}}}}}}  # fmt: skip
    assert core.matches({"items": [{"n": 1}]}, schema)
    assert not core.matches({"items": [{"n": "1"}]}, schema)
    assert not core.matches({"items": [{}]}, schema)


# --- the Groq client: keys, rate limits and outages ------------------------------------------------------


def http_error(kind, status, headers=None, body=None):
    request = httpx2.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx2.Response(status, request=request, headers=headers or {})
    return kind("boom", response=response, body=body)


class FakeSDK:
    """Stands in for openai.OpenAI: raises or returns whatever is queued."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7))  # fmt: skip


def client(sdk, slept=None):
    return core.groq_llm(ENV, sdk=sdk, sleep=(slept if slept is not None else []).append)


def test_the_model_name_comes_from_the_environment_and_usage_is_returned():
    sdk = FakeSDK("hi")
    assert client(sdk)([{"role": "user", "content": "x"}], temperature=0) == answer("hi", 11, 7)
    assert sdk.calls[0]["model"] == "test-model" and sdk.calls[0]["temperature"] == 0


@pytest.mark.parametrize("missing", ["GROQ_API_KEY", "LLM_MODEL"])
def test_a_missing_setting_is_named(missing):
    with pytest.raises(core.ConfigError, match=missing):
        core.groq_llm({k: v for k, v in ENV.items() if k != missing})


def test_a_rejected_key_names_the_setting():
    sdk = FakeSDK(http_error(openai.AuthenticationError, 401))
    with pytest.raises(core.ConfigError, match="GROQ_API_KEY"):
        client(sdk)([])
    assert len(sdk.calls) == 1


def test_a_rate_limit_is_retried_with_growing_waits():
    slept = []
    sdk = FakeSDK(http_error(openai.RateLimitError, 429), http_error(openai.RateLimitError, 429), "ok")
    assert client(sdk, slept)([])["content"] == "ok"
    assert slept == [1, 2]


def test_the_servers_retry_after_wins_over_our_own_wait():
    slept = []
    sdk = FakeSDK(http_error(openai.RateLimitError, 429, {"retry-after": "7"}), "ok")
    client(sdk, slept)([])
    assert slept == [7.0]


def test_a_rate_limit_that_never_clears_is_surfaced():
    slept = []
    sdk = FakeSDK(*[http_error(openai.RateLimitError, 429) for _ in range(10)])
    with pytest.raises(core.LLMUnavailable, match="rate limit"):
        client(sdk, slept)([])
    assert len(sdk.calls) == 6 and slept == [1, 2, 4, 8, 16]


@pytest.mark.parametrize("error", [
    openai.APIConnectionError(request=httpx2.Request("POST", "https://api.groq.com")),
    http_error(openai.InternalServerError, 503)], ids=["no-connection", "server-error"])  # fmt: skip
def test_an_outage_is_retried_twice_then_reported_as_unavailable(error):
    sdk = FakeSDK(error, error, error, error)
    with pytest.raises(core.LLMUnavailable):
        client(sdk)([])
    assert len(sdk.calls) == 3


# output_parse_failed: seen live in 2 of 20 calls on 29 Nov, the model's reasoning in place of the JSON.
@pytest.mark.parametrize("code", ["json_validate_failed", "output_parse_failed"])
def test_an_answer_groq_rejects_as_bad_json_goes_to_the_repair_path(code):
    rejected = http_error(openai.BadRequestError, 400,
                          body={"code": code, "failed_generation": "{oops"})  # fmt: skip
    sdk = FakeSDK(rejected, json.dumps(GOOD))
    assert core.understand(client(sdk), "s", "u", SCHEMA) == GOOD
    assert sdk.calls[1]["messages"][2]["content"] == "{oops"


def test_any_other_bad_request_is_not_swallowed():
    with pytest.raises(openai.BadRequestError):
        client(FakeSDK(http_error(openai.BadRequestError, 400, body={"code": "model_not_found"})))([])
