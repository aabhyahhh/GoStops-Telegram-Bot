"""Run a tool the way a flaky backend would, as listed in an eval case's `faults` field.

A fault is {"tool": name, "kind": kind, "times": 1}; `checkout_first` also takes "booking".
"""

from agent import db, tools

KINDS = {
    "timeout",  # nothing applied
    "timeout_after_apply",  # applied, but the answer is lost
    "error_500",  # nothing applied
    "partial",  # fails midway; the transaction must undo the first half
    "stale_read",  # a read answers from before the agent's first write
    "bad_schema",  # answers in an unknown shape
    "checkout_first",  # the guest checks out between the agent's read and its write
}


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
        tool, kind = fault.get("tool"), fault.get("kind")
        if tool not in tools.REGISTRY or kind not in KINDS:
            raise ValueError(f"unknown tool or fault kind: {fault}")
        if kind == "stale_read" and tool not in tools.READS:
            raise ValueError(f"stale_read only applies to reads: {fault}")
        if kind == "checkout_first" and "booking" not in fault:
            raise ValueError(f"checkout_first needs a booking: {fault}")

    def _take(self, name):
        for fault in self.pending:
            if fault["tool"] == name and fault["times"] > 0:
                fault["times"] -= 1
                return fault
        return None

    def call(self, name, *args, **kwargs):
        if name not in tools.REGISTRY:
            raise tools.UnknownTool(name)
        run = tools.REGISTRY[name][0]
        fault = self._take(name)
        kind = fault["kind"] if fault else None
        conn = self.conn

        if kind == "timeout":
            raise tools.ToolTimeout(name)
        if kind == "error_500":
            raise tools.ToolServerError(name)
        if kind == "partial":
            with db.transaction(conn):
                run(conn, *args, **kwargs)
                raise tools.PartialFailure(name)
        if kind == "checkout_first":
            conn.execute("UPDATE bookings SET status = 'checked_out' WHERE id = ?", (fault["booking"],))
        if kind == "stale_read":
            conn = self.snapshot

        result = run(conn, *args, **kwargs)
        if kind == "timeout_after_apply":
            raise tools.ToolTimeout(name)
        if kind == "bad_schema":
            result = {"data": None, "version": 2}
        return tools.check_result(name, result)
