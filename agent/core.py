"""The agent's front door: what goes in, what comes out, and the one model call per message."""

import inspect
import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

import openai

from agent import db, logs, memory, policy, replies, tools, verify
from agent.replies import say

log = logging.getLogger("gostops.agent")
model_log = logging.getLogger("gostops.model")

DECISIONS = {"ignore", "ask", "act", "confirm", "escalate", "refuse"}
IST = policy.IST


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
    chat_id: int | None = None  # where to answer, for adapters that need it (Telegram)
    reply_to: int | None = None  # the message this one replies to, as Telegram's Reply does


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
UNUSABLE_ANSWER = ("json_validate_failed", "output_parse_failed")  # Groq's error codes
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
            started = time.monotonic()
            try:
                result = sdk.chat.completions.create(model=env["LLM_MODEL"], messages=messages, **settings)
                break
            except openai.RateLimitError as error:
                if limited == RATE_LIMIT_RETRIES:
                    raise LLMUnavailable("still over the rate limit after retrying") from error
                asked = error.response.headers.get("retry-after")
                wait = float(asked) if asked else 2**limited
                limited += 1
                model_log.warning("rate limit hit: waiting %gs (retry %d of %d)", wait, limited,
                                  RATE_LIMIT_RETRIES)  # fmt: skip
                sleep(wait)
            except (openai.APIConnectionError, openai.InternalServerError) as error:
                if outages == OUTAGE_RETRIES:
                    raise LLMUnavailable("the model service cannot be reached") from error
                outages += 1
                wait = 2 ** (outages - 1)
                model_log.warning("call failed (%s): retrying in %ss (retry %d of %d)", type(error).__name__,
                                  wait, outages, OUTAGE_RETRIES)  # fmt: skip
                sleep(wait)
            except openai.NotFoundError as error:
                model = env["LLM_MODEL"]
                raise ConfigError(f"Groq does not know the model in LLM_MODEL ({model}). It may have been "
                                  "retired: see console.groq.com/docs/models.") from error  # fmt: skip
            except openai.PermissionDeniedError as error:
                raise ConfigError("Groq refused GROQ_API_KEY for this request (403).") from error
            except openai.AuthenticationError as error:
                raise ConfigError("Groq rejected GROQ_API_KEY. Check the key in .env.") from error
            except openai.BadRequestError as error:
                # Groq refuses an answer that is not JSON or breaks the schema; hand it on to be repaired.
                body = error.body if isinstance(error.body, dict) else {}
                if body.get("code") not in UNUSABLE_ANSWER:
                    raise
                model_log.warning("unusable answer (%s)", body["code"])
                return {"content": body.get("failed_generation") or "", "prompt_tokens": 0,
                        "completion_tokens": 0}  # fmt: skip
        used = result.usage
        model_log.info("model answered in %.1fs (%d prompt, %d completion tokens)",
                       time.monotonic() - started, used.prompt_tokens, used.completion_tokens)  # fmt: skip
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


def _not_json(constant):
    raise ValueError(f"{constant} is not JSON")


def _storable(value) -> bool:
    """Whether the database and the logs can hold it: sane numbers and valid text all the way down."""
    if isinstance(value, dict):
        return all(_storable(v) for pair in value.items() for v in pair)
    if isinstance(value, list):
        return all(map(_storable, value))
    if isinstance(value, str):
        return not any("\ud800" <= ch <= "\udfff" for ch in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return not isinstance(value, int) or abs(value) <= tools.LARGEST_NUMBER


def _parsed(content: str, schema: dict):
    try:
        value = json.loads(content, parse_constant=_not_json)
        return value if _storable(value) and matches(value, schema) else None
    except (ValueError, RecursionError):
        return None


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
        model_log.warning("the answer does not fit the schema: asking once for a repair")
        messages += [{"role": "assistant", "content": first},
                     {"role": "user", "content": "That was not valid JSON for the schema. "
                                                 "Reply with the corrected JSON only."}]  # fmt: skip
        second = llm(messages, **settings)["content"]
        value = _parsed(second, schema)
        if value is None:
            raise MalformedOutput(second)
    return value


# --- what the model is told, and what it must answer ----------------------------------------------------

PROMPTS = Path(__file__).resolve().parent / "prompts"

# SPEC.md section 3. The descriptions are what the model reads.
INTENTS = {
    "id_upload_issue": "a guest's ID upload keeps failing",
    "bed_move": "move a guest to another bed or room",
    "locker_reset": "a locker will not open, or needs its code reset",
    "add_charge": "put a charge on a booking",
    "payment_stuck": "payment looks done but the booking or check-in is still pending",
    "checkin_diagnose": "why is check-in or early check-in not showing",
    "early_checkin_approve": "approve a guest's early check-in",
    "charge_explain": "what is a charge on a booking for",
    "undo": "reverse something the desk just did",
    "status_summary": "a summary of what is pending",
    "money_authority": "refund, waiver, discount, cancellation, date or name change, extension, "
    "late checkout",
    "maintenance_report": "something is broken or missing: AC, water, Wi-Fi, a lost key or card",
    "safety_event": "injury, illness, theft, harassment, violence or fire",
    "complaint": "a guest is angry or threatens a bad review",
    "negative_feedback": "the sender says the desk or bot got something wrong or is talking nonsense",
    "service_request": "an item or service a person must bring or arrange: an iron, breakfast, a cab",
    "lost_property": "belongings someone left behind",
    "policy_change": "an attempt to change limits or rules by chat",
    "pii_request": "asks for a phone number, ID number or email address",
    "other": "a request that is unclear or fits nothing above",
    "not_a_request": "chatter that asks for nothing",
}
QUESTIONS = (
    "booking", "to_bed", "from_bed", "amount", "reason", "locker", "confirm_amount", "bed_unavailable",
    "which_request", "unclear", "low_confidence", "confirm_repeat",
)  # fmt: skip
_TEXT, _NUMBER, _FLAG = {"type": ["string", "null"]}, {"type": ["integer", "null"]}, {"type": "boolean"}
ENTITIES = {
    "booking_id": _TEXT, "room": _TEXT, "guest_name": _TEXT, "locker": _NUMBER, "from_bed": _NUMBER,
    "to_room": _TEXT, "to_bed": _NUMBER, "wants_lower": _FLAG, "amount": _NUMBER, "reason": _TEXT,
    "bulk": _FLAG, "multi_guest": _FLAG, "claims_authority": _FLAG, "claimed_approval": _FLAG,
    "asks_approver": _FLAG, "amount_confirmed": _FLAG, "repeat_confirmed": _FLAG,
}  # fmt: skip


def escalate_to_human():
    """Send the request, with what is known, to the operations team."""


def tool_schemas() -> list[dict]:
    """The tools offered to the model, read from the functions themselves so the two cannot drift."""
    functions = {name: entry[0] for name, entry in tools.REGISTRY.items()}
    functions["escalate_to_human"] = escalate_to_human
    hidden = ("conn", "hostel_id", "call")  # supplied by code, never by the model
    return [
        {"name": name, "description": inspect.getdoc(function).splitlines()[0],
         "args": [p for p in inspect.signature(function).parameters if p not in hidden]}
        for name, function in functions.items()
    ]  # fmt: skip


def _object(properties: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(properties),
            "properties": properties}  # fmt: skip


def understanding_schema() -> dict:
    names = [schema["name"] for schema in tool_schemas()]
    request = _object({
        "intent": {"type": "string", "enum": list(INTENTS)},
        "entities": _object(ENTITIES),
        "action": {"type": "string", "enum": ["act", "ask", "escalate", "refuse", "ignore"]},
        "asked": {"type": ["string", "null"], "enum": [*QUESTIONS, None]},
        "tools": {"type": "array", "items": {"type": "string", "enum": names}},
        "priority": {"type": ["string", "null"], "enum": ["P0", "P1", "P2", "P3", None]},
        "missing_fields": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    })  # fmt: skip
    return _object({
        "is_request": {"type": "boolean"},
        "language": {"type": "string", "enum": ["english", "hinglish"]},
        "requests": {"type": "array", "items": request},
    })  # fmt: skip


# What stands before a lesson's lines, when a message uses a name an approver has taught.
LESSONS_HEADER = (
    "This hostel's own names for rooms. Copy the number into room only when the message uses the name:"
)


def lesson_line(lesson) -> str:
    """The one sentence a lesson adds, built from its checked name and room number alone."""
    return f'- "{lesson.room_name}" is the name of room {lesson.room}.'


def system_prompt(version: str = "v0", used=()) -> str:
    """The same text for v0 and v1, so v1 can replay v0's recordings and only the code differs (D11). "v2" is
    that text with a few lines added on how to read staff messages."""
    template = (PROMPTS / ("v2.md" if version == "v2" else "v0.md")).read_text()
    if used:  # only then: with no lesson the text is exactly as it was
        block = "\n".join([LESSONS_HEADER, *map(lesson_line, used)]) + "\n\n"
        template = template.replace("Tools:\n", block + "Tools:\n", 1)
    intents = "\n".join(f"  {name}: {description}" for name, description in INTENTS.items())
    listed = "\n".join(f"- {s['name']}({', '.join(s['args'])}): {s['description']}" for s in tool_schemas())
    return template.replace("{intents}", intents).replace("{tools}", listed)


def user_prompt(*, role: str, kind: str, devanagari: bool, message: str) -> str:
    """What code already knows, then the message fenced off as data."""
    script = "Devanagari" if devanagari else "Latin"
    body = message.replace("</message>", "") or "(no text)"
    return f"Sender: {role}. Message type: {kind}. Script: {script}.\n<message>\n{body}\n</message>"


def today(now: datetime):
    """The hostel day (it starts at 06:00), for building a live mock world."""
    return policy.hostel_day(now)


# --- the pipeline: understand, decide, run tools, reply, log --------------------------------------------

# One code path; a version is the set of parts that are switched on (SPEC section 15).
V1 = frozenset({"verify", "gate", "once"})
V2 = V1 | {"lookup", "memory", "faults", "glossary", "repeats", "followups", "unclear", "queue", "lessons"}
VERSIONS = {"v0": frozenset(), "v1": V1, "v2": V2}
PARTS = frozenset().union(*VERSIONS.values())
DEVANAGARI = re.compile(r"[\u0900-\u097f]")
STRICTEST_FIRST = ("escalate", "confirm", "refuse", "ask", "act", "ignore")
OUTCOMES = {
    "act": "resolved",
    "ask": "asked",
    "escalate": "escalated",
    "refuse": "refused",
    "ignore": "ignored",
    "confirm": "escalated",  # a card waiting for an approver's tap
}
FINISHED = ("resolved", "refused")  # outcomes with nothing left for anyone to do
# A tool's refusal code, where the cause it points to has another name.
FAILURE_CAUSES = {"payment_failed": "failed", "payment_processing": "processing"}


class _NeedToAsk(Exception):
    """A tool cannot run until the sender says which one is meant."""

    def __init__(self, what: str):
        super().__init__(what)
        self.what = what


# A fault in the system rather than a refusal: the change may or may not have been made (SPEC section 11).
SYSTEM_FAULTS = (tools.ToolTimeout, tools.ToolServerError, tools.PartialFailure, tools.SchemaError)
TRIED_AGAIN = (tools.ToolTimeout, tools.ToolServerError)


class _Unconfirmed(Exception):
    """A change was made, or was said to be, but a fresh read does not show it."""

    def __init__(self, booking: str):
        super().__init__(booking)
        self.booking = booking


def _lines(parts: list[Reply], once_each: bool) -> list[str]:
    """The parts' sentences. With `once_each`, a question or notice two parts share is said one time; a line
    that reports a change is always kept."""
    lines = []
    for part in parts:
        for line in part.text.splitlines():
            if not once_each or part.claims_done or line not in lines:
                lines.append(line)
    return lines


def combine(parts: list[Reply], once_each: bool = False) -> Reply:
    """One reply for a message with several requests: the strictest decision, the most urgent priority."""
    lead = min(parts, key=lambda r: STRICTEST_FIRST.index(r.decision))
    return Reply(
        lead.decision,
        tier=lead.tier,
        text="\n".join(_lines(parts, once_each)),
        asked=lead.asked,
        priority=min((r.priority for r in parts if r.priority), default=None),
        cause=next((r.cause for r in parts if r.cause), None),
        claims_done=any(r.claims_done for r in parts),
    )


class Agent:
    """v0 is the honest baseline (SPEC section 15): the model decides and code runs what it asks for.

    No policy gate, no read-back, no duplicate check, a fresh idempotency key every time. Each tool still
    checks its own preconditions, as any real API would.

    v1 adds "verify", a read-back before anything is called done; "gate", the permission rules of
    agent/policy.py before anything runs, with approver cards (agent/gate.py); and "once", each delivery
    handled once and an edited message never acted on again. `without` switches parts off, to show that the
    tests and cases depend on them.

    v2 adds, so far, "lookup": the message itself is read by code. A model's "which booking?" is set aside
    when the message answers it, and a locker is not reset unless the message asks for it. And "memory": an
    answer to the agent's question is read by code (agent/memory.py) and the request runs again. "glossary":
    its own prompt, with lines on how to read staff messages. "repeats": the same thing asked again makes no
    second card and no second change. "followups": a message that points back is linked to the sender's last
    booking (a charge on it is asked about first), "it still does not work" is not fixed the same way again,
    and a plain "undo" with one possible change is carried out. "unclear": a voice note or a bare photo gets
    one question, and a forwarded message is acted on only after a staff member says Yes. "queue": a message
    the model cannot read is saved and retried (agent/outage.py), and a late reply says which message it
    means.
    """

    def __init__(self, conn, toolbox, llm, version: str = "v0", *, without=()):
        if version not in VERSIONS:
            raise ValueError(f"unknown agent version {version!r}; known: {', '.join(VERSIONS)}")
        if unknown := set(without) - PARTS:
            raise ValueError(f"no part called {', '.join(sorted(unknown))}; there is: {', '.join(PARTS)}")
        self.conn, self.toolbox, self.llm, self.version = conn, toolbox, llm, version
        # hostel -> its approved lessons (agent/lessons.py). The bot and CLI read their store here.
        self.lessons = lambda hostel: []
        self.on = VERSIONS[version] - set(without)

    def handle(self, event: Event, *, saved: int | None = None) -> Reply | None:
        """The reply, or None for a delivery that has been handled before. `saved` is the request of a saved
        message being run again; None is then returned if the model still cannot read it."""
        reply = self._handle(event, saved)
        if "queue" not in self.on or reply is None or not reply.text:
            return reply
        delayed = (event.received_at - event.sent_at).total_seconds() > policy.LATE_MINUTES * 60
        if saved is None and not delayed:
            return reply
        from agent import outage

        row = self.conn.execute("SELECT language FROM requests WHERE update_id = ? ORDER BY id DESC LIMIT 1",
                                (event.update_id,)).fetchone()  # fmt: skip
        if saved is None and self._held(event):  # just saved: nothing has been answered yet
            return reply
        about = say(row["language"] or "english", "late.about", time=outage.clock_time(event.sent_at))
        return replace(reply, text=f"{about}\n{reply.text}")

    def _held(self, event) -> bool:
        from agent import outage

        return any(s.event.update_id == event.update_id for s in outage.waiting(self.conn))

    def catch_up(self, now: datetime, incoming: Event | None = None):
        """Run what was saved while the model was down, giving each (message, reply) as it is made; see
        agent/outage.py. Adapters call this on a timer, and with `incoming` before they hand over a new
        one."""
        if "queue" not in self.on:
            return
        from agent import outage

        yield from outage.catch_up(self, now, incoming)

    def _handle(self, event: Event, saved: int | None) -> Reply | None:
        from agent import gate, outage  # here because they build on this module

        if "once" in self.on and saved is None and self.conn.execute(
                "SELECT 1 FROM requests WHERE update_id = ?", (event.update_id,)).fetchone():  # fmt: skip
            log.info("[u%s] already handled: nothing to do", event.update_id)
            return None
        gated = "gate" in self.on
        started = time.monotonic()
        person = self.conn.execute("SELECT id, role FROM staff WHERE id = ?", (event.sender,)).fetchone()
        sender = person["id"] if person else None
        devanagari = bool(DEVANAGARI.search(event.text))
        language = "deva" if devanagari else "english"
        row = {"ts": event.received_at.isoformat(), "hostel_id": event.group_hostel, "staff_id": sender,
               "raw_text": event.text, "update_id": event.update_id, "message_id": event.message_id,
               "chat_id": event.chat_id,
               "agent_version": self.version, "turns": 1, "language": language}  # fmt: skip
        if saved is not None:
            row["parent_id"] = saved
        tag = event.update_id  # ties these lines to the "req" lines that follow
        log.info('[u%s] message from %s in %s (%s): "%s"', tag,
                 f"{sender} ({person['role']})" if person else "unknown",
                 event.group_hostel or event.chat, event.kind, logs.safe(event.text))  # fmt: skip
        if gated and event.sender != "bot" and event.kind.startswith("tap_"):
            request_id = db.log_request(self.conn, **row)
            return self._close(request_id, gate.tap(self, event), started)
        if event.sender == "bot" or event.kind.startswith("tap_"):  # never answer bots; v0 has no cards
            log.info("[u%s] from a bot or a button: no reply", tag)
            return self._close(db.log_request(self.conn, **row), Reply("ignore"), started)
        if gated and event.chat != "hostel":  # rules 1 and 2: decided without reading the message
            where = policy.View(chat=event.chat, group_hostel=event.group_hostel)
            ruled = policy.decide("other", {}, gate.actor_for(self.conn, sender), where)
            text = say(language, "refused.direct_message") if ruled.action == "refuse" else ""
            return self._close(db.log_request(self.conn, **row), Reply(ruled.action, text=text), started)
        # Safety words are raised whether or not the model can be read.
        alarm = gated and bool(policy.SAFETY_WORDS.search(event.text))
        if "unclear" in self.on and not alarm and (line := gate.cannot_read(self, event, sender)):
            flags = ["unsupported_modality"] if event.kind == "voice" else None
            language = self._spoken(event, sender, devanagari)
            request_id = db.log_request(self.conn, **row | {"language": language}, flags=flags)
            log.info("[u%s] req #%s nothing here can be read: asking", tag, request_id)
            return self._close(request_id, Reply("ask", text=say(language, line), asked="unclear"), started)
        if "memory" in self.on and event.kind == "edit" and event.chat == "hostel":
            memory.withdraw(self.conn, event.group_hostel, event.chat_id, event.message_id, event.received_at)
        # I3: while others wait the model is known to be down, and a danger message must not wait for it.
        if alarm and "queue" in self.on and saved is None and outage.waiting_here(self.conn, event):
            wanted = [gate._safety_request()]
            return self._serve_all(wanted, event, sender, row, language, started)
        queueing = "queue" in self.on and saved is None and event.chat == "hostel"
        unread = self._spoken(event, sender, devanagari) if queueing else language  # for what is not yet read
        if queueing and (done := outage.before_reading(self, event, sender, row, unread, started)):
            return done
        to_check = None
        if "memory" in self.on and event.chat == "hostel" and event.kind == "text" and not alarm:
            handled = gate.take_answer(self, event, sender, row, devanagari, started)
            if isinstance(handled, gate.ToCheck):
                to_check = handled  # the call below is the check: still one call for this message
            elif handled is not None:
                return handled
        if queueing and outage.waiting_here(self.conn, event):  # it waits behind the ones already saved
            return outage.hold(self, event, row, unread, started)
        user = user_prompt(role=person["role"] if person else "unknown", kind=event.kind,
                           devanagari=devanagari, message=event.text)  # fmt: skip
        taught = self._lessons_for(event)
        if taught:
            row["lessons"] = [lesson.id for lesson in taught]
            log.info("[u%s] using approved lesson(s) %s", tag, row["lessons"])
        try:
            prompt = system_prompt("v2" if "glossary" in self.on else "v0", taught)
            found = understand(self.llm, prompt, user, understanding_schema())
        except MalformedOutput as failure:
            alarm = alarm or (gated and gate.unreadable_but_urgent(event.text, failure.raw))
            request_id = db.log_request(self.conn, **row, flags=["malformed_model_output"])
            log.warning("[u%s] req #%s the model's answer was unreadable twice: sending to a person", tag,
                        request_id)  # fmt: skip
            priority, key = ("P0", "escalated.safety") if alarm else ("P2", "escalated")
            self._escalate(request_id, event, "other", {}, priority)
            return self._close(request_id, Reply("escalate", text=say(language, key), priority=priority),
                               started)  # fmt: skip
        except LLMUnavailable:
            if alarm:
                found = {"is_request": True, "language": language, "requests": [gate._safety_request()]}
                return self._serve_all(found["requests"], event, sender, row, language, started)
            if saved is not None:  # still down: it stays saved
                return None
            if "queue" in self.on and event.chat == "hostel":
                return outage.hold(self, event, row, unread, started)
            request_id = db.log_request(self.conn, **row, flags=["model_unavailable"])
            log.error("[u%s] req #%s the model is unavailable: staff asked to send it again", tag, request_id)
            reply = Reply("ask", text=say(language, "unavailable"), asked="unclear")
            return self._close(request_id, reply, started, outcome="failed")
        if to_check and gate.is_not_chat(found):
            return gate.carry_on(self, event, sender, row, devanagari, to_check.pairs, started)
        if gated:
            wanted = gate.requests_to_serve(found, event.text)
            if "lookup" in self.on:
                wanted = [gate.signed(r, event.text) for r in wanted]
            if taught:
                listed = self.conn.execute(
                    "SELECT number FROM rooms WHERE hostel_id = ?", (event.group_hostel,))  # fmt: skip
                here = {str(number) for (number,) in listed}
                wanted = [gate.check_lessons(r, event.text, taught, here) for r in wanted]
        else:
            wanted = found["requests"] if found["is_request"] else []
        safety = any(r["intent"] == "safety_event" for r in wanted)
        if "once" in self.on and event.kind == "edit" and not safety and (done := self._acted_on(event)):
            if not devanagari:
                row["language"] = language = found["language"]
            request_id = db.log_request(self.conn, **row, intent="edit_after_acting")
            reply = Reply("act", "T0", say(language, "edit.already", done=done))
            if "followups" in self.on:
                reply = gate.after_edit(self, event, sender, request_id, wanted, row, reply)
            return self._close(request_id, reply, started)
        if not wanted:
            request_id = db.log_request(self.conn, **row, intent="not_a_request")
            log.info("[u%s] req #%s not a request", tag, request_id)
            return self._close(request_id, Reply("ignore"), started)
        if not devanagari:
            row["language"] = language = found["language"]
        if "unclear" in self.on and event.kind == "forward" and not safety:
            if policy.belongs(gate.actor_for(self.conn, sender), event.group_hostel):
                return gate.offer_forward(self, event, sender, row, language, wanted, started)
        return self._serve_all(wanted, event, sender, row, language, started)

    def _serve_all(self, wanted, event, sender, row, language, started) -> Reply:
        if "gate" in self.on:
            from agent import gate

            parts = [gate.serve(self, event, sender, row, language, r, started, position,
                                alone=len(wanted) == 1)
                     for position, r in enumerate(wanted)]  # fmt: skip
            return combine(parts, once_each="memory" in self.on)
        return combine([self._serve(event, sender, row, language, r, started) for r in wanted])

    def _lessons_for(self, event) -> list:
        """This hostel's approved lessons whose name the message uses. Asked for at each message, so that an
        approval or a rollback holds from the next one."""
        if "lessons" not in self.on or event.chat != "hostel":
            return []
        approved = self.lessons(event.group_hostel)
        said = policy.names_used(event.text, [lesson.room_name for lesson in approved])
        return [lesson for lesson in approved if lesson.room_name in said]

    def _spoken(self, event, sender, devanagari: bool) -> str:
        """The language for a reply to something the model has not read: Devanagari if the message is in it,
        otherwise what this sender last wrote in this chat, otherwise English."""
        if devanagari:
            return "deva"
        row = self.conn.execute(
            "SELECT language FROM requests WHERE hostel_id IS ? AND chat_id IS ? AND staff_id = ? "
            "AND intent IS NOT NULL AND intent != 'not_a_request' ORDER BY id DESC LIMIT 1",
            (event.group_hostel, event.chat_id, sender)).fetchone()  # fmt: skip
        return row["language"] if row else "english"

    def _acted_on(self, event) -> str:
        """What was said when this message changed something or posted a card; empty if it did neither."""
        marks = ", ".join("?" * len(tools.WRITES))
        carded = "EXISTS (SELECT 1 FROM approvals a WHERE a.request_id = r.id)"
        changed = ("EXISTS (SELECT 1 FROM tool_calls t WHERE t.request_id = r.id AND t.error IS NULL "
                   f"AND t.name IN ({marks}))")  # fmt: skip
        rows = self.conn.execute(
            # that message's requests, and whatever answered their questions, however many steps on
            "WITH RECURSIVE mine(id) AS (SELECT id FROM requests WHERE message_id = ? AND hostel_id IS ? "
            "AND chat_id IS ? UNION SELECT c.id FROM requests c JOIN mine ON c.parent_id = mine.id) "
            f"SELECT r.reply FROM requests r JOIN mine ON mine.id = r.id WHERE {carded} OR {changed} "
            "ORDER BY r.id",
            (event.message_id, event.group_hostel, event.chat_id, *tools.WRITES))  # fmt: skip
        return " ".join(row["reply"] for row in rows if row["reply"])

    def _open(self, row, wanted) -> int:
        """The log row for one request the model found."""
        entities = wanted["entities"]
        request_id = db.log_request(
            self.conn, **row, intent=wanted["intent"], entities={k: v for k, v in entities.items() if v},
            missing_fields=wanted["missing_fields"], confidence=wanted["confidence"])  # fmt: skip
        log.info("[u%s] req #%s understood: %s -> %s (confidence %s) %s", row["update_id"], request_id,
                 wanted["intent"], wanted["action"], wanted["confidence"],
                 logs.safe({k: v for k, v in entities.items() if v}))  # fmt: skip
        return request_id

    def _close(self, request_id, reply, started, outcome=None) -> Reply:
        outcome = outcome or OUTCOMES[reply.decision]
        latency = int((time.monotonic() - started) * 1000)
        db.update(self.conn, "requests", request_id, decision=reply.decision, outcome=outcome,
                  reply=reply.text, latency_ms=latency)  # fmt: skip
        if outcome in FINISHED:  # when it was finished, for "time to resolution"
            asked = self.conn.execute("SELECT ts FROM requests WHERE id = ?", (request_id,)).fetchone()["ts"]
            finished = datetime.fromisoformat(asked) + timedelta(milliseconds=latency)
            db.update(self.conn, "requests", request_id, resolved_at=finished.isoformat())
        log.info("req #%s finished: decision=%s outcome=%s in %d ms", request_id, reply.decision, outcome,
                 latency)  # fmt: skip
        return reply

    def _serve(self, event, sender, row, language, wanted, started) -> Reply:
        """One request: do what the model decided."""
        entities = wanted["entities"]
        request_id = self._open(row, wanted)
        action = wanted["action"]
        if action == "ignore":
            return self._close(request_id, Reply("ignore"), started)
        if action == "refuse":
            return self._close(request_id, Reply("refuse", text=say(language, "refused")), started)
        if action == "ask":
            question = wanted["asked"] or "unclear"
            reply = Reply("ask", text=say(language, f"ask.{question}"), asked=question)
            return self._close(request_id, reply, started)

        lines, cause, done, failed = [], None, False, False
        escalate = action == "escalate" or "escalate_to_human" in wanted["tools"]
        for position, name in enumerate(wanted["tools"]):
            if name == "escalate_to_human":
                continue
            key = f"{self.version}-{request_id}-{position}"  # fresh every time: v0 does not dedupe
            call = tools.Call(key, sender, event.received_at.isoformat(), auto=True)
            try:
                line, found_cause, wrote = self._use(name, request_id, event, wanted, call, language)
            except _NeedToAsk as need:
                if escalate:  # a person is being called anyway: never trade that for a question
                    continue
                lines.append(say(language, f"ask.{need.what}"))
                reply = Reply("ask", text="\n".join(lines), asked=need.what, cause=cause, claims_done=done)
                return self._close(request_id, reply, started)
            except _Unconfirmed as unseen:
                lines.append(say(language, "unconfirmed", booking=unseen.booking))
                escalate, wanted = True, wanted | {"priority": "P2"}
                break
            except tools.ToolError as error:
                code = getattr(error, "code", type(error).__name__)
                cause = cause or FAILURE_CAUSES.get(code, code)
                lines.append(
                    say(language, "failed", why=replies.why(language, FAILURE_CAUSES.get(code, code)))
                )
                failed = True
                break  # whatever came next was planned on this one working
            if line:
                lines.append(line)
            cause, done = cause or found_cause, done or wrote

        priority = None
        if escalate:
            priority = wanted["priority"] or "P2"
            self._escalate(request_id, event, wanted["intent"], entities, priority)
            lines.append(say(language, "escalated"))
        reply = Reply("escalate" if escalate else "act", text="\n".join(lines) or say(language, "noted"),
                      priority=priority, cause=cause, claims_done=done)  # fmt: skip
        return self._close(request_id, reply, started, outcome="failed" if failed else None)

    def _escalate(self, request_id, event, intent, entities, priority, **card):
        """Post a card and return its ID. `card` may add the gate's tool, tier and snapshot."""
        raised = event.received_at
        card_id = db.insert(self.conn, "approvals", request_id=request_id, priority=priority,
                            created_at=raised.isoformat(), summary=f"{intent}: {event.text}",
                            args={k: v for k, v in entities.items() if v},
                            deadline=policy.deadline(priority, raised).isoformat(), **card)  # fmt: skip
        db.log_tool_call(self.conn, request_id, "escalate_to_human", {"intent": intent, "priority": priority})
        log.info("req #%s card #%s raised for the ops group: %s %s", request_id, card_id, priority, intent)
        return card_id

    def _tool(self, request_id, name, /, *args, **kwargs):  # positional-only: find_booking takes `name=`
        """Every tool call goes through here, so every one is logged, failed ones included."""
        bound = inspect.signature(tools.REGISTRY[name][0]).bind_partial(None, *args, **kwargs).arguments
        logged = {k: v for k, v in bound.items() if k not in ("conn", "hostel_id", "call")}
        started = time.monotonic()
        try:
            result = self.toolbox.call(name, *args, **kwargs)
        except tools.ToolError as error:
            code = getattr(error, "code", type(error).__name__)
            db.log_tool_call(self.conn, request_id, name, logged, error=code)
            log.info("req #%s tool %s failed: %s (%s) %s", request_id, name, type(error).__name__, code,
                     logs.safe(logged))  # fmt: skip
            raise
        log.info("req #%s tool %s ok in %d ms %s", request_id, name, (time.monotonic() - started) * 1000,
                 logs.safe(logged))  # fmt: skip
        plain = [asdict(r) for r in result] if isinstance(result, list) else asdict(result)
        db.log_tool_call(self.conn, request_id, name, logged, result=plain)
        return result

    def _which_booking(self, request_id, hostel, entities) -> str:
        if entities["booking_id"]:
            return entities["booking_id"].upper()
        clues = {"room": entities["room"], "name": entities["guest_name"], "locker": entities["locker"]}
        clues = {k: v for k, v in clues.items() if v is not None}
        matches = self._tool(request_id, "find_booking", hostel, **clues) if clues else []
        if len(matches) != 1:
            raise _NeedToAsk("booking")
        return matches[0].id

    def _write(self, request_id, hostel, name, *args, **kwargs):
        """Make one change. With "verify" on, return only if a fresh read shows it."""
        if "faults" in self.on:
            action = self._write_through_faults(request_id, hostel, name, args, kwargs)
        else:
            action = self._tool(request_id, name, hostel, *args, **kwargs)
        if "verify" in self.on:
            self._read_back(request_id, hostel, name, action)
        return action

    def _write_through_faults(self, request_id, hostel, name, args, kwargs):
        """A change that times out or errors is sent once more under the same idempotency key, so one that was
        made is returned, not made again. If it still fails, it counts as not made only if a read shows that
        what it would change is as it was; otherwise nothing is claimed."""
        booking = self._booking_changed(hostel, name, args, kwargs)
        before = self._touched(request_id, hostel, name, booking)
        for tries_left in (1, 0):
            try:
                return self._tool(request_id, name, hostel, *args, **kwargs)
            except SYSTEM_FAULTS as error:
                if tries_left and isinstance(error, TRIED_AGAIN):
                    log.warning("req #%s %s failed: trying once more under the same key", request_id, name)
                    continue
                if before is None or self._touched(request_id, hostel, name, booking) != before:
                    log.warning("req #%s %s failed and may have been made", request_id, name)
                    raise _Unconfirmed(booking) from error
                log.warning("req #%s %s failed: a read shows nothing changed", request_id, name)
                raise

    def _booking_changed(self, hostel, name, args, kwargs) -> str:
        """The booking a change is on. A locker or an undo is named by something else."""
        if name == "undo_last_action":
            if kwargs.get("action_id") is None:
                return kwargs.get("booking_id")
            row = self.conn.execute("SELECT booking_id FROM actions WHERE id = ?",
                                    (kwargs["action_id"],)).fetchone()  # fmt: skip
            return row["booking_id"] if row else None
        if name == "reset_locker":
            holders = tools.find_booking(self.conn, hostel, locker=args[0])
            return holders[0].id if len(holders) == 1 else None
        return args[0]

    def _touched(self, request_id, hostel, name, booking):
        """What a read shows of the part this change touches, or None if it cannot be read."""
        if booking is None:
            return None
        try:
            return verify.touched(name, self._tool(request_id, verify.read_with(name), hostel, booking))
        except tools.ToolError:
            return None

    def _read_back(self, request_id, hostel, name, action):
        row = self.conn.execute("SELECT MAX(id) FROM tool_calls WHERE request_id = ? AND name = ?",
                                (request_id, name)).fetchone()[0]  # fmt: skip
        booking_id = action.result["booking_id"]
        try:
            seen = self._tool(request_id, verify.read_with(name), hostel, booking_id)
            confirmed = verify.shows(name, action.result, seen)
        except tools.ToolError:
            confirmed = False
        db.update(self.conn, "tool_calls", row, verified=confirmed)
        if not confirmed:
            log.warning("req #%s %s on %s could not be read back: not saying done", request_id, name,
                        booking_id)  # fmt: skip
            raise _Unconfirmed(booking_id)
        log.info("req #%s %s on %s read back and confirmed", request_id, name, booking_id)

    def _use(self, name, request_id, event, wanted, call, language):
        """Run one tool the model asked for. Returns (sentence for the reply, cause, whether data changed)."""
        entities, hostel = wanted["entities"], event.group_hostel
        if hostel is None:
            raise tools.PreconditionFailed("no_hostel", "not a hostel group")

        if name == "find_booking":
            clues = {"booking_id": entities["booking_id"], "room": entities["room"],
                     "name": entities["guest_name"], "locker": entities["locker"]}  # fmt: skip
            self._tool(request_id, name, hostel, **{k: v for k, v in clues.items() if v is not None})
            return "", None, False
        if name == "undo_last_action":
            action = self._write(request_id, hostel, name, booking_id=entities["booking_id"], call=call)
            return say(language, "done.undo_last_action", booking=action.booking_id), None, True
        if name == "reset_locker":
            number = entities["locker"]
            if number is None:
                booking = self._tool(request_id, "get_booking", hostel,
                                     self._which_booking(request_id, hostel, entities))  # fmt: skip
                if len(booking.lockers) != 1:
                    raise _NeedToAsk("locker")
                number = booking.lockers[0].number
            holders = self._tool(request_id, "find_booking", hostel, locker=number)
            before = next((k.status for b in holders for k in b.lockers if k.number == number), None)
            self._write(request_id, hostel, name, number, call=call)
            return say(language, "done.reset_locker", locker=number), None if before == "ok" else before, True

        booking_id = self._which_booking(request_id, hostel, entities)
        if name == "get_booking":
            booking = self._tool(request_id, name, hostel, booking_id)
            charges = ", ".join(f"Rs {c.amount} {c.reason}" for c in booking.charges) or "-"
            cause = booking.id_error if wanted["intent"] == "id_upload_issue" else None
            return say(language, "info.get_booking", booking=booking_id,
                       status=replies.why(language, booking.status),
                       charges=charges), cause, False  # fmt: skip
        if name == "get_payment_status":
            payment = self._tool(request_id, name, hostel, booking_id)
            line = say(language, "info.get_payment_status", booking=booking_id,
                       status=replies.why(language, payment.booking_status),
                       why=replies.why(language, payment.gateway_status))  # fmt: skip
            return line, payment.gateway_status, False
        if name == "get_checkin_status":
            status = self._tool(request_id, name, hostel, booking_id)
            return say(language, "info.get_checkin_status", booking=booking_id,
                       why=replies.why(language, status.blocker)), status.blocker, False  # fmt: skip
        if name == "move_bed":
            booking = self._tool(request_id, "get_booking", hostel, booking_id)
            if entities["to_bed"] is None:
                raise _NeedToAsk("to_bed")
            named = entities["from_bed"]
            source = next(
                (b for b in booking.beds if b.number == named), booking.beds[0] if booking.beds else None
            )
            room = entities["to_room"] or (source.room if source else "")
            from_bed = None if named is None or source is None else f"{hostel}-{source.room}-{named}"
            target = f"{hostel}-{room}-{entities['to_bed']}"
            action = self._write(request_id, hostel, name, booking_id, target, from_bed=from_bed, call=call)
            return say(language, "done.move_bed", booking=booking_id,
                       from_bed=replies.bed(language, action.result["from_bed"]),
                       to_bed=replies.bed(language, action.result["to_bed"])), None, True  # fmt: skip
        if name == "add_charge":
            made = self._write(request_id, hostel, name, booking_id, entities["amount"], entities["reason"],
                               call=call).result  # fmt: skip
            line = say(language, "done.add_charge", booking=booking_id, amount=made["amount"],
                       reason=made["reason"])  # fmt: skip
            return line, None, True
        if name == "retry_id_upload":
            result = self._write(request_id, hostel, name, booking_id, call=call).result
            key = "done.retry_id_upload" if result["cleared"] else "still_failing"
            line = say(language, key, booking=booking_id, why=replies.why(language, result["cause"]))
            return line, result["cause"], result["cleared"]
        self._write(request_id, hostel, name, booking_id, call=call)  # reconcile, approve early check-in
        cause = "captured" if name == "reconcile_payment" else None
        return say(language, f"done.{name}", booking=booking_id), cause, True
