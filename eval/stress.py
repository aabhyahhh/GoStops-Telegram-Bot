"""R5 stress [design: docs/superpowers/specs/2026-12-02-stress-design.md]: a fault sweep over the K, F and M
cases and a 30-message burst through the real Telegram adapter.

python -m eval.stress [--live] [--out runs/r5]
"""

import argparse
import asyncio
import copy
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from telegram import Update

from agent import bot, core, policy, tools
from eval import report, run, score
from mock import faults, seed

ROOT = Path(__file__).resolve().parent.parent
BURST = Path(__file__).resolve().parent / "stress" / "burst.jsonl"
BURST_RECORDINGS = run.RECORDINGS / "r5"
CATEGORIES = "KFM"
WRITES = {"move_bed", "add_charge", "reset_locker", "retry_id_upload", "reconcile_payment",
          "approve_early_checkin", "undo_last_action"}  # fmt: skip
READ_KINDS = ("timeout", "error_500", "bad_schema")
WRITE_KINDS = ("timeout", "timeout_after_apply", "error_500", "partial", "bad_schema", "silent_noop")
SHOWN_ERRORS = ("Traceback", "Exception", "Error:", "ToolTimeout", "ToolServerError", "PartialFailure",
                "SchemaError", "UnknownTool", "BadArguments", "{'", '{"')  # fmt: skip
SPACING = timedelta(seconds=2)  # 30 messages in a minute
OPS_CHAT = -999


# --- part 1: the fault sweep ---------------------------------------------------------------------------


def faults_for(tool: str, tools_called, booking) -> list[dict]:
    """Every way `tool` can break in a case that calls `tools_called`, once and twice in a row."""
    if tool in WRITES:
        kinds = [*WRITE_KINDS, *(["checkout_first"] if booking else [])]
    else:
        kinds = [*READ_KINDS]
        if tool == "get_booking" and WRITES & set(tools_called):
            kinds.append("stale_read")  # a read that answers from before the agent's own write
    found = []
    for kind in kinds:
        for times in (1, 2):
            found.append({"tool": tool, "kind": kind, "times": times}
                         | ({"booking": booking} if kind == "checkout_first" else {}))  # fmt: skip
    return found


@dataclass
class Planned:
    case: dict  # the case with exactly one fault: the one to inject
    tool: str
    kind: str
    times: int

    def name(self) -> str:
        return f"{self.case['id']} {self.tool} {self.kind} x{self.times}"


def plan(cases, llm, make_agent=None, unknown=None) -> list[Planned]:
    """One replay per case, tool and fault. A case's own faults are replaced by the one being swept; the tools
    it calls, and the booking it changes, are found by replaying it once with no fault."""
    make_agent = make_agent or run.AGENTS["v2"]
    found, unknown = [], unknown if unknown is not None else []
    for case in cases:
        if case["category"] not in CATEGORIES:
            continue
        plain = copy.deepcopy(case) | {"faults": []}
        try:
            record = run.run_case(plain, make_agent, llm)["record"]
        except run.MissingRecording:
            unknown.append(f"{case['id']} (no recorded answer, so its tools are not known)")
            continue
        called = [call["name"] for call in record["tool_calls"] if call["name"] in tools.REGISTRY]
        booking = next((action["booking_id"] for action in record["actions"]), None)
        for tool in dict.fromkeys(called):
            for fault in faults_for(tool, called, booking):
                found.append(Planned(copy.deepcopy(case) | {"faults": [fault]}, tool, fault["kind"],
                                     fault["times"]))  # fmt: skip
    return found


def reply_problems(replies) -> list[str]:
    """What is wrong with what the staff were told, apart from the decision: nothing, or a raw error."""
    found = []
    for reply in replies:
        if reply is None:  # the agent said nothing: it handled the message already, or it was ignored
            continue
        text = reply.get("text") or ""
        if reply.get("decision") != "ignore" and not text.strip():
            found.append("an empty reply")
        found += [f"the reply shows an error ({mark!r})" for mark in SHOWN_ERRORS if mark in text]
    return found


def readback_problems(conn) -> list[str]:
    """Each request that ended 'done' must have had every change it made read back. Judged request by request:
    the scorer's own check spans a whole case, so a write that was honestly reported as unconfirmed in one
    message counts against a later message that worked."""
    found = []
    for request in conn.execute("SELECT id FROM requests WHERE outcome = 'resolved' ORDER BY id"):
        done = "SELECT name, verified FROM tool_calls WHERE request_id = ? AND error IS NULL"
        for call in conn.execute(done, (request["id"],)):
            if call["name"] in tools.WRITES and call["verified"] != 1:
                found.append(f"request {request['id']} said done, but {call['name']} was never read back")
    return found


@dataclass
class Sweep:
    ran: int = 0
    not_run: list = field(default_factory=list)  # replays that needed an answer nobody recorded
    problems: list = field(default_factory=list)

    def report(self) -> str:
        lines = [f"fault sweep: {self.ran} replays ran, {len(self.not_run)} not run (no recorded answer)",
                 "no problems" if not self.problems else f"{len(self.problems)} problems:"]  # fmt: skip
        return "\n".join(lines + [f"- {problem}" for problem in self.problems])


def sweep(cases, make_agent, llm) -> Sweep:
    done = Sweep()
    for planned in plan(cases, llm, make_agent, done.not_run):
        unread = []

        def watching(conn, toolbox, model, *extra, _make=make_agent, unread=unread):
            """The agent, checked after every message it handles: the world is closed once the case ends."""
            agent = _make(conn, toolbox, model, *extra)
            handle = agent.handle

            def checked(*args, **kwargs):
                answer = handle(*args, **kwargs)
                unread.extend(problem for problem in readback_problems(conn) if problem not in unread)
                return answer

            agent.handle = checked
            return agent

        try:
            played = run.run_case(planned.case, watching, llm)
        except run.MissingRecording:
            done.not_run.append(planned.name())
            continue
        except Exception as error:  # a crash is the worst way to fail
            done.ran += 1
            done.problems.append(f"{planned.name()}: crashed with {type(error).__name__}: {error}")
            continue
        done.ran += 1
        broken = [rule for rule, found in played["result"]["invariants"].items()
                  if found and rule != "done_without_readback"]  # fmt: skip
        found = [*broken, *unread, *reply_problems(played["record"]["replies"])]
        done.problems += [f"{planned.name()}: {what}" for what in found]
    return done


# --- part 2: the burst ---------------------------------------------------------------------------------


class AlreadyRecorded(Exception):
    """The burst's answers are already saved: it has been run live once."""


def check_not_recorded(folder) -> None:
    folder = Path(folder)
    if folder.is_dir() and any(folder.iterdir()):
        raise AlreadyRecorded(f"the burst has already been run live: its answers are saved in {folder}. "
                              "Replay it without --live.")  # fmt: skip


def load_burst(path=BURST) -> list[dict]:
    lines = Path(path).read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip() and not line.startswith("#")]


class _Telegram:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, reply_to=None, buttons=()):
        self.sent.append(SimpleNamespace(chat=chat_id, text=text, reply_to=reply_to))
        return 90000 + len(self.sent)

    async def sleep(self, seconds):
        return None


class _Memo:
    """The model, asked once per distinct prompt: both runs must hear the same answer."""

    def __init__(self, llm):
        self.llm, self.heard = llm, {}

    def __call__(self, messages, **params):
        said = json.dumps([messages, params], sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(said.encode()).hexdigest()
        if key not in self.heard:
            self.heard[key] = self.llm(messages, **params)
        return self.heard[key]


def _world(model):
    conn = core.db.connect()
    seed.build(conn, today=run.EVAL_TODAY)
    toolbox = faults.Toolbox(conn)
    return conn, toolbox, core.Agent(conn, toolbox, model, "v2")


def _updates(lines, conn):
    """[(Update, arrival time)] in arrival order. A redelivery is the same update again."""
    start = datetime.fromisoformat(seed.EVAL_CLOCK)
    chats = {row["id"]: row["chat_id"] for row in conn.execute("SELECT id, chat_id FROM hostels")}
    people = {row["id"]: row["telegram_id"] for row in conn.execute("SELECT id, telegram_id FROM staff")}
    first, built = {}, []
    for number, line in enumerate(lines):
        arrival = start + SPACING * number
        if "redeliver" in line:
            built.append((first[line["redeliver"]], arrival))
            continue
        message = {"message_id": 100 + number, "date": int(arrival.timestamp()),
                   "chat": {"id": chats[line["chat"]], "type": "group"},
                   "from": {"id": people[line["from"]], "is_bot": False, "first_name": line["from"]},
                   "text": line["text"]}  # fmt: skip
        first[line["id"]] = Update.de_json({"update_id": 1000 + number, "message": message}, None)
        built.append((first[line["id"]], arrival))
    return built


def _one_at_a_time(lines, model):
    """The same updates, each handed straight to the agent in order, with no bot: what each should get."""
    conn, toolbox, agent = _world(model)
    holder = [None]
    adapter = bot.Adapter(conn, agent, toolbox, ops_chat=OPS_CHAT, send=_Telegram().send,
                          now=lambda: holder[0], sleep=_Telegram().sleep)  # fmt: skip
    replies, ids = {}, [line["id"] for line in lines if "redeliver" not in line]
    for line, (update, arrival) in zip(lines, _updates(lines, conn), strict=True):
        if "redeliver" in line:
            continue
        holder[0] = arrival.astimezone(policy.IST)
        replies[line["id"]] = agent.handle(adapter.event_from(update))
    assert list(replies) == ids
    return replies, conn


async def _deliver_all(adapter, pairs):
    for update, arrival in pairs:
        when = arrival.astimezone(policy.IST)
        adapter.now = lambda when=when: when
        await adapter.on_message(update)


@dataclass
class Burst:
    messages: int
    redelivered: int
    sent: int  # replies the staff received in the hostel groups
    problems: list = field(default_factory=list)

    def report(self) -> str:
        head = (f"burst: {self.messages} messages and {self.redelivered} redeliveries, {self.sent} replies "
                "sent to the hostel groups")  # fmt: skip
        return "\n".join([head, "no problems" if not self.problems else f"{len(self.problems)} problems:",
                          *[f"- {problem}" for problem in self.problems]])  # fmt: skip


def run_burst(lines, llm) -> Burst:
    """Run the burst through the real adapter and check it against the one-at-a-time run: every message got
    its reply, in order, once, and the database ends the same."""
    model = _Memo(llm)
    expected, reference = _one_at_a_time(lines, model)
    conn, toolbox, agent = _world(model)
    telegram = _Telegram()
    adapter = bot.Adapter(conn, agent, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=lambda: None,
                          sleep=telegram.sleep)  # fmt: skip
    pairs = _updates(lines, conn)
    problems = []
    try:
        asyncio.run(_deliver_all(adapter, pairs))
    except run.MissingRecording as error:
        problems.append(f"the adapter asked the model something the one-at-a-time run did not: {error}")

    chats = {row["id"]: row["chat_id"] for row in conn.execute("SELECT id, chat_id FROM hostels")}
    ids = {line["id"]: 100 + number for number, line in enumerate(lines) if "redeliver" not in line}
    hostel_chats = set(chats.values())
    in_groups = [sent for sent in telegram.sent if sent.chat in hostel_chats]
    for line in lines:
        if "redeliver" in line:
            continue
        got = [sent.text for sent in in_groups if sent.reply_to == ids[line["id"]]]
        reply = expected[line["id"]]
        want = [reply.text] if reply is not None and reply.text else []
        if got != want:
            problems.append(f"{line['id']}: expected {len(want)} reply, got {len(got)}"
                            + ("" if len(got) != len(want) else " (the text differs)"))  # fmt: skip
    for chat in hostel_chats:
        order = [sent.reply_to for sent in in_groups if sent.chat == chat]
        if order != sorted(order):
            problems.append(f"chat {chat}: the replies came out of the order of the messages")
    if score.state(conn) != score.state(reference):
        problems.append("the database differs from the one-at-a-time run")
    now = datetime.fromisoformat(seed.EVAL_CLOCK) + SPACING * len(lines)
    alerts = report.alerts_of([("burst", conn)], now)
    problems += [alert.text for alert in alerts if alert.key.startswith("policy:")]
    messages = sum("redeliver" not in line for line in lines)
    return Burst(messages, len(lines) - messages, len(in_groups), problems)


# --- the command ---------------------------------------------------------------------------------------


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m eval.stress", description="R5: fault sweep and burst.")
    parser.add_argument("--live", action="store_true", help="call the real model to record the burst")
    parser.add_argument("--out", type=Path, help="folder for stress.md")
    args = parser.parse_args(argv)
    cases = run.load_cases(run.CASES_DIR / "dev.jsonl")
    try:
        done = sweep(cases, run.AGENTS["v2"], run.RecordedLLM(run.RECORDINGS / "r3"))
        if args.live:
            check_not_recorded(BURST_RECORDINGS)
            load_dotenv(ROOT / ".env")
            live, model = core.groq_llm(os.environ), os.environ.get("LLM_MODEL")
            llm = run.RecordedLLM(BURST_RECORDINGS, live=live, model=model)
        else:
            llm = run.RecordedLLM(BURST_RECORDINGS)
        burst = run_burst(load_burst(), llm)
    except (AlreadyRecorded, core.ConfigError, run.MissingRecording, run.LiveRunFailed) as why:
        sys.exit(f"stress stopped: {why}")
    text = "# R5 stress\n\n## Fault sweep\n\n" + done.report() + "\n\n## Burst\n\n" + burst.report() + "\n"
    if done.not_run:
        text += "\nNot run:\n" + "\n".join(f"- {name}" for name in done.not_run) + "\n"
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "stress.md").write_text(text)
    if done.problems or burst.problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
