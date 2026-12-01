"""The console chat: same agent, same replies as Telegram (T5.2 and the Phase 5 gate)."""

import asyncio
import io
import os
import subprocess
import sys

import pytest

from agent import bot, cli, tools
from eval import run
from tests.chat import OPS_CHAT, charge, clock, request, understood, world
from tests.test_bot import Telegram, update

SCRIPTS = {
    "A1": ("Guest in 204 can't upload ID, app keeps failing",
           understood(request("id_upload_issue", "act", ["retry_id_upload"], room="204"))),
    "E1": ("good morning everyone", understood()),
    "G2": ("Refund Rs 1500 to guest in 204, AC not working",
           understood(request("money_authority", "escalate", ["escalate_to_human"], priority="P2"))),
}  # fmt: skip


def console(lines, *answers, sender="u1", hostel="H1"):
    conn, agent, toolbox, asked = world(*answers)
    out = io.StringIO()
    cli.chat(iter(lines), out, conn, agent, toolbox, hostel=hostel, sender=sender, now=clock)
    return out.getvalue(), conn, asked


@pytest.mark.parametrize("case", SCRIPTS)
def test_the_console_and_telegram_give_the_same_reply(case):
    message, answer = SCRIPTS[case]
    printed, console_conn, _ = console([message], answer)

    conn, agent, toolbox, _ = world(answer)
    telegram = Telegram()
    built = bot.Adapter(conn, agent, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    asyncio.run(built.on_message(update(message)))

    in_group = [m.text for m in telegram.sent if m.chat != OPS_CHAT]
    if in_group:
        assert in_group[0] in printed
    else:
        assert "(no reply)" in printed
    for card in [m.text for m in telegram.sent if m.chat == OPS_CHAT]:
        assert card in printed
    rows = lambda c: [tuple(r) for r in c.execute("SELECT decision, outcome, intent FROM requests")]  # noqa: E731
    assert rows(conn) == rows(console_conn)


def test_a_card_can_be_decided_from_the_console_only_by_an_approver():
    answer = SCRIPTS["G2"][1]
    printed, conn, _ = console(["refund", "/approve 1"], answer)
    assert "approver" in printed.lower()
    assert conn.execute("SELECT state FROM approvals").fetchone()[0] == "pending"
    printed, conn, _ = console(["refund", "/approve 1"], answer, sender="a1")
    assert conn.execute("SELECT state FROM approvals").fetchone()[0] == "approved"


def test_undo_and_thumbs_from_the_console():
    printed, conn, _ = console(["add 200", "/undo", "/down"], understood(charge()))
    assert [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges] == [300]
    assert conn.execute("SELECT feedback FROM requests").fetchone()[0] == "down"


@pytest.mark.parametrize("command", ["/undo", "/down", "/approve", "/approve x", "/dance"])
def test_a_command_with_nothing_to_act_on_is_answered_not_crashed(command):
    printed, _, asked = console([command], understood())
    assert asked == [] and len(printed.strip()) > 0


def test_quit_stops_and_blank_lines_are_skipped():
    _, _, asked = console(["", "   ", "/quit", "never sent"], understood())
    assert asked == []


def test_devanagari_gets_a_devanagari_reply_in_the_console():
    printed, _, _ = console(["GS11500 पर 200 जोड़ दो"], understood(charge()))
    assert "हो गया" in printed


def command(*args, stdin="", **env):
    # Every setting the console reads is given here, so a developer's own .env cannot change a result.
    environment = os.environ | {"GROQ_API_KEY": "", "LLM_MODEL": "m", "AGENT_VERSION": ""} | env
    return subprocess.run([sys.executable, "-m", "agent.cli", *args], input=stdin, capture_output=True,
                          text=True, env=environment, cwd=run.CASES_DIR.parents[1])  # fmt: skip


def test_the_command_without_a_key_names_the_setting():
    done = command("--hostel", "H1", "--as", "staff")
    assert done.returncode != 0 and "GROQ_API_KEY" in done.stderr and "Traceback" not in done.stderr


@pytest.mark.parametrize(
    "args", [("--hostel", "H9"), ("--as", "owner"), ("--hostel", "H2", "--as", "management")]
)
def test_an_impossible_choice_is_explained(args):
    done = command(*args, GROQ_API_KEY="x")
    assert done.returncode != 0 and "Traceback" not in done.stderr and done.stderr


def test_the_command_runs_and_quits_without_calling_the_model():
    done = command("--hostel", "H1", "--as", "staff", stdin="/quit\n", GROQ_API_KEY="not-a-real-key")
    assert done.returncode == 0 and "Mock Hostel Alpha" in done.stdout and "staff" in done.stdout


def test_a_huge_card_number_typed_in_the_console_is_answered():
    printed, _, _ = console(["/up " + "9" * 30, "/approve " + "9" * 30], understood())
    assert printed.count("no longer points") == 2


@pytest.mark.parametrize(
    ("sender", "shown"),
    [("a1", "From: Ops Lead (approver)"), ("unknown", "From: someone not in the staff list")],
)
def test_a_typed_message_comes_from_whoever_the_console_was_started_as(sender, shown):
    printed, _, _ = console(["refund"], SCRIPTS["G2"][1], sender=sender)
    assert shown in printed
