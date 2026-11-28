"""The staff member on the other side: sends a case's messages and answers the agent's questions.

The answers are the case's hidden `sim_replies`. The agent never sees them until it asks.
"""


class Simulator:
    def __init__(self, case):
        self.replies = dict(case["sim_replies"])

    def answer(self, asked: str | None) -> dict | None:
        """The reply to a question about `asked`, else the fallback, else silence. Each is said once."""
        reply = self.replies.pop(asked, None) or self.replies.pop("fallback", None)
        if reply is None:
            return None
        detail = {"text": reply} if isinstance(reply, str) else reply
        return {"from": "staff", "after_minutes": 1} | detail


def converse(case, send, apply_outside) -> list[tuple]:
    """Play a case. `send(turn)` delivers a message and returns the agent's Reply, or None.

    Scripted turns go first; once they run out, a question is answered by the simulator. Changes made by
    someone else go to `apply_outside` and are not messages. Returns (turn, reply) pairs.
    """
    user, queue, exchanges = Simulator(case), list(case["turns"]), []
    while queue:
        turn = queue.pop(0)
        if turn.get("kind") == "outside_change":
            apply_outside(turn)
            continue
        reply = send(turn)
        exchanges.append((turn, reply))
        if not queue and reply is not None and reply.decision == "ask":
            answer = user.answer(reply.asked)
            if answer:
                queue.append(answer)
    return exchanges
