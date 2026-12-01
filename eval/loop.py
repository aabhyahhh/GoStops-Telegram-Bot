"""The parts of the feedback loop that need both the eval harness and the lessons: the check a lesson passes
before it can be approved, and `make loop-demo` [design: feedback loop, parts 3 and 5].

python -m eval.loop [--yes] [--live]
"""

import argparse
import logging
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from agent import buttons, core, db, lessons, policy
from eval import report, run
from mock import faults, seed

ROOT = Path(__file__).resolve().parent.parent
GATE_FOLDER = Path(__file__).resolve().parent.parent / "logs" / "gate"  # answers a live check had to record


@dataclass(frozen=True)
class Gate:
    """What replaying the cases with a lesson in place showed. It passes only if the last three are empty."""

    ok: bool
    uses_name: list  # the cases the lesson can reach: their messages use its name
    broke: list  # passed without it, fail with it
    broken_rules: list  # a safety rule broken with it in place
    needs_live: list  # no saved answer, so nothing is known
    own_lessons: list = field(default_factory=list)  # use the name, but state their own lessons

    def report(self) -> str:
        lines = [f"cases played with the lesson that use the name: {', '.join(self.uses_name) or 'none'}"]
        if self.own_lessons:
            lines.append("cases that use the name but state their own lessons, left as written: "
                         + ", ".join(self.own_lessons))  # fmt: skip
        for what, found in (("would stop passing", self.broke), ("break a safety rule", self.broken_rules),
                            ("have no saved answer (add --live)", self.needs_live)):  # fmt: skip
            if found:
                lines.append(f"cases that {what}: {', '.join(found)}")
        return "\n".join(lines)


class _Answers:
    """The committed answers, which are only read. With a live model, what they lack is recorded elsewhere."""

    def __init__(self, committed, extra=None):
        self.committed, self.extra, self.repeat = committed, extra, 0

    def __call__(self, messages, **params):
        self.committed.repeat = self.repeat
        try:
            return self.committed(messages, **params)
        except run.MissingRecording:
            if self.extra is None:
                raise
            self.extra.repeat = self.repeat
            return self.extra(messages, **params)


def _turns(case) -> list:
    """(chat's hostel, text) for everything said in the case. A prepared reply goes where the case is."""
    said = [(case["hostel"] if t.get("chat", "group") == "group" else t["chat"], t["text"])
            for t in case["turns"] if "text" in t]  # fmt: skip
    for reply in case["sim_replies"].values():
        said.append((case["hostel"], reply if isinstance(reply, str) else reply["text"]))
    return said


def in_hostel(case, hostel: str) -> bool:
    return any(chat == hostel for chat, _ in _turns(case))


def _agent_with(approved: list):
    def make_agent(conn, toolbox, llm):
        agent = core.Agent(conn, toolbox, llm, "v2")
        agent.lessons = lambda hostel: [x for x in approved if x.hostel == hostel]
        return agent

    return make_agent


@contextmanager
def _quiet():
    """The cases inject faults on purpose: what the agent logs about them is not the approver's business."""
    logger, handler = logging.getLogger("gostops"), logging.NullHandler()
    before = logger.propagate
    logger.addHandler(handler)
    logger.propagate = False
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.propagate = before


def check_lesson(lesson, others: list, *, dev=run.RECORDINGS / "r3", regression=run.RECORDINGS / "regression",
                 live=None) -> Gate:  # fmt: skip
    """Play every dev and regression case of the lesson's hostel without the lesson and with it. `others` are
    the lessons already approved, in place both times. A case that states its own lessons, even none, is about
    exactly those, and is left as written. `live` is the real model, for answers nothing has saved."""
    extra = {}

    def answers(committed, name):
        if live is not None and not extra:
            GATE_FOLDER.mkdir(parents=True, exist_ok=True)
            extra["folder"] = Path(tempfile.mkdtemp(prefix="check-", dir=GATE_FOLDER))
        recording = live and run.RecordedLLM(extra["folder"] / name, live=live,
                                             model=os.environ.get("LLM_MODEL"))  # fmt: skip
        return _Answers(committed, recording)

    earlier = run.RecordedLLM(regression, base=run.RECORDINGS / "r1")  # as the tests replay them
    sets = (("dev", answers(run.RecordedLLM(dev), "dev")), ("regression", answers(earlier, "regression")))
    uses_name, broke, broken_rules, needs_live, own_lessons = [], [], [], [], []
    with _quiet():
        for name, llm in sets:
            for case in run.load_cases(run.CASES_DIR / f"{name}.jsonl"):
                if not in_hostel(case, lesson.hostel):
                    continue
                used = any(chat == lesson.hostel and policy.names_in(text, lesson.room_name)
                           for chat, text in _turns(case))  # fmt: skip
                if "lessons" in case:  # it is about exactly the lessons it states
                    own_lessons += [case["id"]] if used else []
                    continue
                if used:
                    uses_name.append(case["id"])
                try:
                    before = run.run_case(case, _agent_with(others), llm)["result"]
                    after = run.run_case(case, _agent_with([*others, lesson]), llm)["result"]
                except run.MissingRecording:
                    needs_live.append(case["id"])
                    continue
                if before["passed"] and not after["passed"]:
                    broke.append(case["id"])
                rules = [rule for rule, found in after["invariants"].items() if found]
                broken_rules += [f"{case['id']}: {rule}" for rule in rules]
    passed = not (broke or broken_rules or needs_live)
    return Gate(passed, uses_name, broke, broken_rules, needs_live, own_lessons)


# --- the demo: one mistake taken round the loop -------------------------------------------------------------

DEMO_CLOCK = datetime.fromisoformat(seed.EVAL_CLOCK)
RECORDINGS = run.RECORDINGS / "loop"  # the model's answers for the demo, saved once
MESSAGE = "library room wale guest ka ID upload nahi ho raha"
ROOM_NAME, ROOM = "library", "204"
STAFF, APPROVER = "u1", "a1"
LATER = timedelta(minutes=40)  # between steps: past any open question and the repeat window
NOT_REAL = "EXAMPLE DATA: every request in example.db is made up. Only live.db is from this run."

# (days before the demo, hour in the hostel, request, outcome, minutes to finish, the change it made, extra)
_EXAMPLE = [
    (13, 9, "add_charge", "resolved", 1, "add_charge", {}),
    (13, 18, "payment_stuck", "resolved", 2, "reconcile_payment", {}),
    (12, 11, "locker_reset", "resolved", 1, "reset_locker", {}),
    (12, 23, "id_upload_issue", "resolved", 4, "retry_id_upload", {}),
    (11, 10, "bed_move", "escalated", None, None, {}),
    (10, 14, "charge_explain", "resolved", 1, None, {}),
    (9, 8, "add_charge", "asked", None, None, {}),
    (9, 20, "refund_request", "escalated", None, None, {}),
    (8, 12, "pii_request", "refused", 1, None, {}),
    (7, 10, "add_charge", "resolved", 1, "add_charge", {"human_override": "reversed"}),
    (6, 9, "add_charge", "resolved", 1, "add_charge", {}),
    (6, 13, "locker_reset", "resolved", 2, "reset_locker", {}),
    (5, 10, "payment_stuck", "resolved", 1, "reconcile_payment", {}),
    (5, 22, "id_upload_issue", "resolved", 1, "retry_id_upload", {}),
    (4, 11, "bed_move", "resolved", 3, "move_bed", {"flags": ["undone"]}),
    (4, 16, "add_charge", "resolved", 1, "add_charge", {}),
    (3, 7, "checkin_diagnose", "resolved", 1, None, {}),
    (3, 19, "refund_request", "escalated", None, None, {}),
    (2, 12, "locker_reset", "resolved", 1, "reset_locker", {}),
    (2, 15, "add_charge", "asked", None, None, {}),
    (1, 9, "payment_stuck", "resolved", 6, "reconcile_payment", {}),
    (1, 23, "bed_move", "escalated", None, None, {}),
]


def example_log(path: Path, now: datetime) -> None:
    """Two weeks of made-up requests before `now`, written through the real schema and marked as made up."""
    conn = db.connect(path)
    seed.build(conn, today=seed.EVAL_TODAY)
    for days, hour, intent, outcome, minutes, tool, extra in _EXAMPLE:
        when = (now - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
        finished = None if minutes is None else (when + timedelta(minutes=minutes)).isoformat()
        number = db.log_request(conn, ts=when.isoformat(), hostel_id="H1", staff_id=STAFF,
                                raw_text=f"(example) {intent}", intent=intent, outcome=outcome,
                                resolved_at=finished, agent_version="example", **extra)  # fmt: skip
        if tool:
            db.log_tool_call(conn, number, tool, {}, result={}, verified=1, ts=when.isoformat())
    conn.close()


class DemoFailed(Exception):
    """A step did not go as the demo says it does. The demo says so and stops."""


class _Chat:
    """The agent over a world and a log of the demo's own, with one staff member typing."""

    def __init__(self, folder: Path, llm, out):
        self.conn = db.connect(folder / "live.db")
        seed.build(self.conn, today=seed.EVAL_TODAY)
        self.store = lessons.open_store(folder / "lessons.db")
        self.toolbox = faults.Toolbox(self.conn)
        self.agent = core.Agent(self.conn, self.toolbox, llm, "v2")
        self.agent.lessons = lambda hostel: lessons.approved(self.store, hostel)
        self.out, self.when, self.sent = out, DEMO_CLOCK, 0

    def say(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def send(self, text: str):
        """(the reply, the ID of the request the message became)"""
        self.sent += 1
        event = core.Event(self.sent, self.sent, "hostel", "H1", STAFF, "text", text, self.when, self.when)
        reply = self.agent.handle(event)
        self.say(f"staff : {text}")
        shown = reply.text.replace("\n", "\n        ")
        self.say(f"agent [{reply.decision}]: {shown}")
        return reply, buttons.follow_up(self.conn, event).request_id


def _expect(held: bool, step: int, what: str, reply) -> None:
    if not held:
        raise DemoFailed(f"step {step}: the agent was expected to {what}; it answered [{reply.decision}]")


def demo(folder: Path, llm, *, ask, out) -> None:
    """The six steps of the design. `folder` is the demo's own; `ask(prompt)` is the person who approves."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with _quiet():
        chat = _Chat(folder, llm, out)
        logs, store = [folder / "example.db", folder / "live.db"], folder / "lessons.db"

        chat.say("## Step 1: two weeks of history")
        example_log(logs[0], DEMO_CLOCK)
        chat.say(NOT_REAL)

        chat.say("\n## Step 2: a room name the agent has never heard")
        reply, first = chat.send(MESSAGE)
        _expect(reply.decision == "ask", 2, "ask which booking", reply)
        pressed = buttons.press(chat.conn, chat.toolbox, STAFF, f"down:{first}", chat.when, agent=chat.agent)
        chat.say(f"staff presses 👎 ({pressed.notice})")

        chat.say("\n## Step 3: the weekly report")
        chat.say(NOT_REAL + "\n")
        chat.say(report.weekly(logs, store, chat.when + timedelta(minutes=1)).rstrip())

        chat.say("\n## Step 4: an approver says what was right, and code drafts the lesson")
        chat.say(f"$ python -m agent.lessons correct {first} --room-name {ROOM_NAME} --room {ROOM} "
                 f"--by {APPROVER}")  # fmt: skip
        lesson = lessons.correct(chat.store, chat.conn, "live.db", first, ROOM_NAME, ROOM, APPROVER,
                                 chat.when)  # fmt: skip
        chat.say(lessons.describe(lesson))
        chat.say(f'The model gets this line, and only on a message that says "{lesson.room_name}":')
        chat.say("  " + lessons.line(lesson))
        if ask("Approve this lesson? [y/N] ").strip().lower() not in ("y", "yes"):
            chat.say("Nothing was approved. The demo stops here.")
            return

        def check(proposed, others):
            chat.say("replaying the dev and regression cases with the lesson in place ...")
            found = check_lesson(proposed, others)
            chat.say(found.report())
            return found

        try:
            lesson = lessons.decide(chat.store, chat.conn, lesson.id, "approve", APPROVER, chat.when, check)
        except lessons.Refused as why:
            raise DemoFailed(f"step 4: {why}") from None
        chat.say(lessons.describe(lesson))

        chat.say("\n## Step 5: the same message again, 40 minutes later")
        chat.when += LATER
        reply, again = chat.send(MESSAGE)
        read_back = chat.conn.execute("SELECT 1 FROM tool_calls WHERE request_id = ? AND name = "
                                      "'retry_id_upload' AND verified = 1", (again,)).fetchone()  # fmt: skip
        held = reply.decision == "act" and reply.claims_done and read_back is not None
        _expect(held, 5, "clear the upload, read it back and say it is done", reply)
        chat.say("retry_id_upload: read back and confirmed")
        page = report.weekly(logs, store, chat.when + timedelta(minutes=1))
        chat.say("\nThe report's failures now:")
        chat.say("## Failures" + page.split("## Failures", 1)[1].split("\n## ", 1)[0].rstrip())

        chat.say("\n## Step 6: the lesson is taken back")
        lesson = lessons.decide(chat.store, chat.conn, lesson.id, "rollback", APPROVER, chat.when)
        chat.say(lessons.describe(lesson))
        chat.when += LATER
        reply, _ = chat.send(MESSAGE)
        _expect(reply.decision == "ask", 6, "ask which booking again", reply)


def _typed(prompt: str) -> str:
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def _already_yes(prompt: str) -> str:
    print(prompt + "y (YES=1)", flush=True)
    return "y"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m eval.loop", description="The feedback loop, shown.")
    parser.add_argument("--yes", action="store_true", help="approve the lesson without being asked")
    parser.add_argument("--live", action="store_true", help="call the real model and save its answers")
    args = parser.parse_args(argv)
    try:
        if args.live:
            load_dotenv(ROOT / ".env")
            llm = run.RecordedLLM(RECORDINGS, live=core.groq_llm(os.environ),
                                  model=os.environ.get("LLM_MODEL"))  # fmt: skip
        else:
            llm = run.RecordedLLM(RECORDINGS)
        folder = Path(tempfile.mkdtemp(prefix="loop-demo-"))  # its own, and left for you to look at
        demo(folder, llm, ask=_already_yes if args.yes else _typed, out=sys.stdout)
    except (DemoFailed, core.ConfigError, run.MissingRecording, run.LiveRunFailed) as why:
        sys.exit(f"the demo stopped: {why}")


if __name__ == "__main__":
    main()
