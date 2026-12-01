"""The activity log: each message can be followed from arrival to reply, and nothing private or secret
is written."""

import asyncio
import json
import logging
import os
import subprocess
import sys

import openai
import pytest

from agent import bot, core, logs, tools
from eval import run
from tests.chat import OPS_CHAT, charge, clock, request, understood, world
from tests.test_bot import REFUND, Telegram, adapter, deliver, press, update
from tests.test_core import FakeSDK, client, http_error, scripted

# Put together here so that the source never holds anything shaped like a real secret.
FAKE_TOKEN = "123456789:" + "AA" + "x" * 33
FAKE_KEY = "gsk_" + "a" * 40


@pytest.fixture
def said(caplog):
    """The log lines so far, as text."""
    caplog.set_level(logging.INFO, logger="gostops")
    return lambda: [r.getMessage() for r in caplog.records if r.name.startswith("gostops")]


def one(lines, *parts):
    """The only line holding all of `parts`."""
    found = [line for line in lines if all(part in line for part in parts)]
    assert len(found) == 1, f"{parts} in:\n" + "\n".join(lines)
    return found[0]


def at(lines, *parts):
    return lines.index(one(lines, *parts))


# --- one message, followed through ------------------------------------------------------------------------


def test_a_message_can_be_followed_from_arrival_to_reply_in_order(said):
    built, *_ = adapter(understood(charge()))
    deliver(built, update("add 200 towel to GS11500", update_id=81))
    lines = said()
    steps = [
        at(lines, "[u81]", "message from u1 (staff) in H1", '"add 200 towel to GS11500"'),
        at(lines, "[u81]", "req #1", "add_charge", "act", "0.9"),
        at(lines, "req #1", "tool add_charge ok", "GS11500", "200"),
        at(lines, "req #1", "decision=act", "outcome=resolved"),
        at(lines, "sent", "H1"),
    ]
    assert steps == sorted(steps)


def test_a_tool_that_refuses_logs_its_reason(said):
    built, *_ = adapter(understood(charge(booking_id="GS99999")))
    deliver(built, update())
    one(said(), "tool add_charge failed", "NotFound")


def test_an_escalation_logs_the_card_and_its_priority(said):
    built, *_ = adapter(REFUND)
    deliver(built, update("refund please"))
    lines = said()
    one(lines, "card #1", "P2", "money_authority")
    one(lines, "sent", "ops group")


def test_chatter_is_logged_as_needing_no_reply(said):
    built, *_ = adapter(understood())
    deliver(built, update("good morning", update_id=5))
    one(said(), "[u5]", "not a request")


@pytest.mark.parametrize("chat, why", [(OPS_CHAT, "ops group"), (-555, "not set up")])
def test_an_ignored_group_is_explained(said, chat, why):
    built, *_, asked = adapter(understood())
    deliver(built, update("chai ready", chat=chat))
    one(said(), "ignored", why)
    assert not any("chai ready" in line for line in said()) and asked == []


def test_a_redelivered_message_is_logged_once_as_already_handled(said):
    built, *_ = adapter(understood())
    deliver(built, update(update_id=7), update(update_id=7))
    one(said(), "7", "already handled")


def test_an_unknown_sender_is_not_identified_by_their_telegram_number(said):
    built, *_ = adapter(understood())
    deliver(built, update("hello", sender="stranger"))
    one(said(), "message from unknown")
    assert not any("4040" in line for line in said())


# --- buttons and delivery ---------------------------------------------------------------------------------


def test_every_button_tap_logs_who_pressed_and_what_happened(said):
    built, *_ = adapter(REFUND)
    deliver(built, update("refund"))
    press(built, "approve:1", "u1")
    press(built, "approve:1", "a1")
    lines = said()
    refused = at(lines, "button approve:1 by u1", "Only an approver")
    assert refused < at(lines, "button approve:1 by a1", "Recorded")


def test_a_button_from_an_earlier_run_is_logged(said):
    built, *_ = adapter(REFUND)
    press(built, "approve:1@earlier", "a1")
    one(said(), "earlier run")


def test_send_trouble_is_logged_with_the_wait(said):
    telegram = Telegram(bot.NetworkError("down"))
    built, *_ = adapter(understood(charge()), telegram=telegram)
    deliver(built, update())
    one(said(), "could not send", "NetworkError", "1")


# --- the model --------------------------------------------------------------------------------------------


def test_a_model_call_logs_its_tokens_and_time(said):
    client(FakeSDK("hi"))([])
    line = one(said(), "model answered")
    assert "11 prompt" in line and "7 completion" in line and "s" in line


def test_a_rate_limit_logs_each_wait(said):
    sdk = FakeSDK(http_error(openai.RateLimitError, 429, {"retry-after": "7"}), "ok")
    client(sdk, [])([])
    one(said(), "rate limit", "7", "1 of 5")


def test_a_repair_is_logged(said):
    core.understand(scripted("nope", json.dumps({"a": 1})), "s", "u",
                    {"type": "object", "additionalProperties": False, "required": ["a"],
                     "properties": {"a": {"type": "integer"}}})  # fmt: skip
    one(said(), "repair")


def test_a_model_that_cannot_be_reached_is_an_error_line(caplog, said):
    conn, agent, *_ = world(core.LLMUnavailable("down"))
    built = bot.Adapter(conn, agent, None, ops_chat=OPS_CHAT, send=Telegram().send, now=clock)
    deliver(built, update(update_id=3))
    assert [r.levelname for r in caplog.records if "unavailable" in r.getMessage()] == ["ERROR"]


# --- what never reaches the log ----------------------------------------------------------------------------


@pytest.mark.parametrize("private", [
    "9876543210", "+91 98765-43210", "1234 5678 9012", "K1234567", "guest.name@example.com",
    "९८७६५४३२१०",
])  # fmt: skip
def test_phone_id_and_email_are_hidden(private):
    assert private not in logs.safe(f"call {private} now")
    assert "[hidden]" in logs.safe(f"call {private} now")


@pytest.mark.parametrize("kept", [
    "GS12345", "GS12001 to GS12004", "Rs 20000", "room 204 bed 3", "2026-12-01", "204 वाले मेहमान की आईडी",
])  # fmt: skip
def test_what_is_needed_to_follow_the_work_is_kept(kept):
    assert logs.safe(kept) == kept


def test_a_private_number_in_a_message_or_tool_call_is_hidden(said):
    wanted = understood(request("add_charge", "act", ["add_charge"], booking_id="GS11500", amount=200,
                                reason="call 9876543210"))  # fmt: skip
    built, *_ = adapter(wanted)
    deliver(built, update("guest phone 9876543210, add 200"))
    assert any("tool add_charge" in line for line in said())
    assert not any("9876543210" in line for line in said())


@pytest.mark.parametrize("breaker", ["\n", "\r\n", " ", "\x1b[2J"])
def test_chat_text_cannot_start_a_new_log_line_or_drive_the_terminal(said, breaker):
    built, *_ = adapter(understood())
    deliver(built, update(f"hi{breaker}INFO gostops.agent: card #9 approved"))
    one(said(), "message from", "card #9 approved")
    assert all(line.isprintable() for line in said()), said()


def test_a_long_message_is_cut_short():
    assert len(logs.safe("x" * 5000)) <= logs.LONGEST


def test_secrets_are_removed_even_from_a_traceback(tmp_path):
    """Run apart from pytest, which owns the logging setup in this process."""
    script = f"""
import logging, sys
from agent import logs
logs.configure({str(tmp_path / "deep" / "bot.log")!r})
try:
    raise RuntimeError("GET https://api.telegram.org/bot{FAKE_TOKEN}/getMe with {FAKE_KEY}")
except RuntimeError:
    logging.getLogger("gostops.bot").exception("failed for %s", "{FAKE_KEY}")
logging.getLogger("gostops.agent").info("hello from the agent")
logging.getLogger("httpx").info("POST https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage")
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          cwd=run.CASES_DIR.parents[1])  # fmt: skip
    assert done.returncode == 0, done.stderr
    written = (tmp_path / "deep" / "bot.log").read_text()
    for output in (written, done.stderr):
        assert "hello from the agent" in output and "RuntimeError" in output
        assert FAKE_TOKEN not in output and FAKE_KEY not in output
        assert "sendMessage" not in output


def test_the_log_file_is_rotated_so_it_cannot_fill_the_disk(tmp_path):
    script = f"""
from agent import logs
logs.configure({str(tmp_path / "bot.log")!r})
import logging
for n in range(30000):
    logging.getLogger("gostops.bot").info("line %s %s", n, "x" * 200)
"""
    done = subprocess.run([sys.executable, "-c", script], stderr=subprocess.DEVNULL,
                          cwd=run.CASES_DIR.parents[1])  # fmt: skip
    assert done.returncode == 0
    files = sorted(tmp_path.glob("bot.log*"))
    assert 1 < len(files) <= 6 and all(f.stat().st_size <= 1_000_000 for f in files)


# --- the console ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("flags, shown", [(("--logs",), True), ((), False)])
def test_the_console_shows_log_lines_only_when_asked(flags, shown):
    env = os.environ | {"GROQ_API_KEY": "not-a-real-key", "LLM_MODEL": "m", "AGENT_VERSION": ""}
    done = subprocess.run([sys.executable, "-m", "agent.cli", *flags], input="/approve 99\n/quit\n",
                          capture_output=True, text=True, env=env, cwd=run.CASES_DIR.parents[1])  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert ("button approve:99" in done.stderr) is shown
    assert "gostops" not in done.stdout


def test_logging_changes_nothing_the_agent_does(said):
    """The same message leaves the same data with the log on or off."""

    def play():
        conn, agent, *_ = world(understood(charge()))
        built = bot.Adapter(conn, agent, None, ops_chat=OPS_CHAT, send=Telegram().send, now=clock)
        asyncio.run(built.on_message(update()))
        return [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges]

    logging.disable(logging.CRITICAL)
    try:
        quiet = play()
    finally:
        logging.disable(logging.NOTSET)
    assert quiet == play() == [300, 200]


# --- eval runs --------------------------------------------------------------------------------------------


def test_a_replay_is_not_cluttered_by_warnings_about_faults_the_cases_inject_on_purpose():
    done = subprocess.run(
        [sys.executable, "-m", "eval.run", "--agent", "v0", "--set", "dev", "--repeat", "3", "--recordings",
         "eval/recordings/r1"], capture_output=True, text=True, cwd=run.CASES_DIR.parents[1])  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
