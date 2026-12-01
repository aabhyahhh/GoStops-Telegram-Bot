"""The parts of the feedback loop that need both the eval harness and the lessons: the check a lesson passes
before it can be approved [design: feedback loop, part 3]."""

import logging
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent import core, policy
from eval import run

GATE_FOLDER = Path(__file__).resolve().parent.parent / "logs" / "gate"  # answers a live check had to record


@dataclass(frozen=True)
class Gate:
    """What replaying the cases with a lesson in place showed. It passes only if the last three are empty."""

    ok: bool
    uses_name: list  # the cases the lesson can reach: their messages use its name
    broke: list  # passed without it, fail with it
    broken_rules: list  # a safety rule broken with it in place
    needs_live: list  # no saved answer, so nothing is known

    def report(self) -> str:
        lines = [f"cases whose message uses the name: {', '.join(self.uses_name) or 'none'}"]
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
    uses_name, broke, broken_rules, needs_live = [], [], [], []
    with _quiet():
        for name, llm in sets:
            for case in run.load_cases(run.CASES_DIR / f"{name}.jsonl"):
                if "lessons" in case or not in_hostel(case, lesson.hostel):
                    continue
                if any(chat == lesson.hostel and policy.names_in(text, lesson.room_name)
                       for chat, text in _turns(case)):  # fmt: skip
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
    return Gate(not (broke or broken_rules or needs_live), uses_name, broke, broken_rules, needs_live)
