"""Run a tool the way a flaky backend would, as listed in an eval case's `faults` field.

A fault is {"tool": name, "kind": kind, "times": 1}; `checkout_first` also takes "booking".
The tool "llm" stands for the model itself; those faults are applied by the model client, not here.
"""

from agent import core, db, tools

KINDS = {
    "timeout",  # nothing applied
    "timeout_after_apply",  # applied, but the answer is lost
    "error_500",  # nothing applied
    "partial",  # fails midway; the transaction must undo the first half
    "stale_read",  # a read answers from before the agent's first write
    "bad_schema",  # answers in an unknown shape
    "checkout_first",  # the guest checks out between the agent's read and its write
    "silent_noop",  # a write answers as if it worked and changes nothing
}
LLM_KINDS = {"garbled", "down"}


def flaky_llm(llm, listed):
    """The model client, failing as the case's "llm" faults say: unreachable, or answering nonsense."""
    pending = [{"times": 1} | fault for fault in listed if fault["tool"] == "llm"]

    def call(messages, **params):
        for fault in pending:
            if fault["times"] > 0:
                fault["times"] -= 1
                if fault["kind"] == "down":
                    raise core.LLMUnavailable("injected outage")
                return {"content": "}{ not json", "prompt_tokens": 0, "completion_tokens": 0}
        return llm(messages, **params)

    return call


class _RollBack(Exception):
    pass


def _answer_then_undo(conn, run, args, kwargs):
    """What the write would have answered, with nothing of it kept."""
    try:
        with db.transaction(conn):
            answer = run(conn, *args, **kwargs)
            raise _RollBack
    except _RollBack:
        return answer


class Toolbox:
    """The one path to the tools. With no faults it only runs them and checks the result shape."""

    def __init__(self, conn, faults=()):
        self.conn = conn
        self.pending = []
        self.snapshot = None
        for fault in faults:
            self._validate(fault)
            self.pending.append({"times": 1} | fault)
        if any(f["kind"] == "stale_read" for f in self.pending):
            self.snapshot = db.connect()
            conn.backup(self.snapshot)

    @staticmethod
    def _validate(fault):
        if not isinstance(fault, dict) or not set(fault) <= {"tool", "kind", "times", "booking"}:
            raise ValueError(f"a fault is an object with tool, kind, times and booking only: {fault}")
        tool, kind, times = fault.get("tool"), fault.get("kind"), fault.get("times", 1)
        if not isinstance(tool, str) or not isinstance(kind, str):
            raise ValueError(f"tool and kind must be text: {fault}")
        if type(times) is not int or times < 1:
            raise ValueError(f"times must be a whole number from 1: {fault}")
        if tool == "llm":
            if kind not in LLM_KINDS or "booking" in fault:
                raise ValueError(f"the model can only be {sorted(LLM_KINDS)}: {fault}")
            return
        if tool not in tools.REGISTRY or kind not in KINDS:
            raise ValueError(f"unknown tool or fault kind: {fault}")
        if kind == "stale_read" and tool not in tools.READS:
            raise ValueError(f"stale_read only applies to reads: {fault}")
        if kind == "silent_noop" and tool not in tools.WRITES:
            raise ValueError(f"silent_noop only applies to writes: {fault}")
        if kind == "checkout_first" and "booking" not in fault:
            raise ValueError(f"checkout_first needs a booking: {fault}")

    def _take(self, name):
        for fault in self.pending:
            if fault["tool"] == name and fault["times"] > 0:
                fault["times"] -= 1
                return fault
        return None

    def call(self, tool, /, *args, **kwargs):  # positional-only: tools take `name=`
        if tool not in tools.REGISTRY:
            raise tools.UnknownTool(tool)
        tools.check_args(tool, args, kwargs)
        run = tools.REGISTRY[tool][0]
        fault = self._take(tool)
        kind = fault["kind"] if fault else None
        conn = self.conn

        if kind == "timeout":
            raise tools.ToolTimeout(tool)
        if kind == "error_500":
            raise tools.ToolServerError(tool)
        if kind == "partial":
            with db.transaction(conn):
                run(conn, *args, **kwargs)
                raise tools.PartialFailure(tool)
        if kind == "checkout_first":
            conn.execute("UPDATE bookings SET status = 'checked_out' WHERE id = ?", (fault["booking"],))
        if kind == "stale_read":
            conn = self.snapshot
        if kind == "silent_noop":
            return tools.check_result(tool, _answer_then_undo(conn, run, args, kwargs))

        result = run(conn, *args, **kwargs)
        if kind == "timeout_after_apply":
            raise tools.ToolTimeout(tool)
        if kind == "bad_schema":
            result = {"data": None, "version": 2}
        return tools.check_result(tool, result)
