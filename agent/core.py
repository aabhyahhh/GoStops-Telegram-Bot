"""The agent's front door: what goes in, what comes out, and the one model call per message."""

import json
import time
from dataclasses import dataclass
from datetime import datetime

import openai

DECISIONS = {"ignore", "ask", "act", "confirm", "escalate", "refuse"}


class LLMUnavailable(Exception):
    """The model cannot be reached; the message has to be queued and replayed."""


class ConfigError(Exception):
    """A setting is missing or wrong. The message names it."""


class MalformedOutput(Exception):
    """The model's answer did not fit the schema, even after one repair. `raw` is what it said."""

    def __init__(self, raw: str):
        super().__init__("the model did not answer in the expected shape")
        self.raw = raw


@dataclass(frozen=True)
class Event:
    """One incoming message or button tap, already normalised by an adapter (Telegram, CLI or eval)."""

    update_id: int
    message_id: int
    chat: str  # "hostel", "dm" or "unlisted"
    group_hostel: str | None
    sender: str  # a staff id, "unknown" or "bot"
    kind: str  # text, voice, photo, sticker, forward, edit or tap_*
    text: str
    sent_at: datetime
    received_at: datetime


@dataclass(frozen=True)
class Reply:
    decision: str
    tier: str | None = None
    text: str = ""
    asked: str | None = None  # what a question is about: "booking", "amount", ...
    priority: str | None = None
    cause: str | None = None
    claims_done: bool = False  # the text tells staff a change has been made

    def __post_init__(self):
        if self.decision not in DECISIONS:
            raise ValueError(f"unknown decision {self.decision!r}")


# --- the model ----------------------------------------------------------------------------------------

GROQ_URL = "https://api.groq.com/openai/v1"
RATE_LIMIT_RETRIES, OUTAGE_RETRIES = 5, 2
# Reasoning tokens count against this limit, so it is well above the size of the JSON itself.
CALL_SETTINGS = {"temperature": 0, "reasoning_effort": "low", "max_completion_tokens": 1500}


def groq_llm(env, *, sdk=None, sleep=time.sleep):
    """`llm(messages, **settings)` backed by Groq. The model and key come from the environment only."""
    for name in ("GROQ_API_KEY", "LLM_MODEL"):
        if not env.get(name):
            raise ConfigError(f"{name} is not set. Copy .env.example to .env and fill it in "
                              "(replay runs and tests need no key).")  # fmt: skip
    # The SDK's own retries are off so that every wait happens here, where it is tested.
    sdk = sdk or openai.OpenAI(base_url=GROQ_URL, api_key=env["GROQ_API_KEY"], max_retries=0, timeout=60)

    def llm(messages, **settings):
        limited = outages = 0
        while True:
            try:
                result = sdk.chat.completions.create(model=env["LLM_MODEL"], messages=messages, **settings)
                break
            except openai.RateLimitError as error:
                if limited == RATE_LIMIT_RETRIES:
                    raise LLMUnavailable("still over the rate limit after retrying") from error
                asked = error.response.headers.get("retry-after")
                sleep(float(asked) if asked else 2**limited)
                limited += 1
            except (openai.APIConnectionError, openai.InternalServerError) as error:
                if outages == OUTAGE_RETRIES:
                    raise LLMUnavailable("the model service cannot be reached") from error
                sleep(2**outages)
                outages += 1
            except openai.AuthenticationError as error:
                raise ConfigError("Groq rejected GROQ_API_KEY. Check the key in .env.") from error
            except openai.BadRequestError as error:
                # Groq refuses an answer that breaks the schema; hand it on so it can be repaired.
                body = error.body if isinstance(error.body, dict) else {}
                if body.get("code") != "json_validate_failed":
                    raise
                return {"content": body.get("failed_generation") or "", "prompt_tokens": 0,
                        "completion_tokens": 0}  # fmt: skip
        return {"content": result.choices[0].message.content or "",
                "prompt_tokens": result.usage.prompt_tokens,
                "completion_tokens": result.usage.completion_tokens}  # fmt: skip

    return llm


_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
          "boolean": bool, "null": type(None)}  # fmt: skip


def matches(value, schema) -> bool:
    """Whether `value` fits the subset of JSON Schema that the understanding schema uses."""
    kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if not any(
        isinstance(value, _TYPES[k]) and (k == "boolean" or not isinstance(value, bool)) for k in kinds
    ):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        fields = schema["properties"]
        return set(schema["required"]) <= set(value) <= set(fields) and all(
            matches(item, fields[key]) for key, item in value.items()
        )
    return not isinstance(value, list) or all(matches(item, schema["items"]) for item in value)


def _parsed(content: str, schema: dict):
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        return None
    return value if matches(value, schema) else None


def understand(llm, system: str, user: str, schema: dict) -> dict:
    """The one structured call. A malformed answer gets exactly one repair attempt."""
    settings = CALL_SETTINGS | {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "understanding", "strict": True, "schema": schema},
        }
    }
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    first = llm(messages, **settings)["content"]
    value = _parsed(first, schema)
    if value is None:
        messages += [{"role": "assistant", "content": first},
                     {"role": "user", "content": "That was not valid JSON for the schema. "
                                                 "Reply with the corrected JSON only."}]  # fmt: skip
        second = llm(messages, **settings)["content"]
        value = _parsed(second, schema)
        if value is None:
            raise MalformedOutput(second)
    return value
