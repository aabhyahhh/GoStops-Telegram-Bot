"""Shared by the adapter tests: a seeded world, a scripted model and real Telegram update objects."""

import json
from datetime import datetime

from agent import core, db, policy
from mock import faults, seed
from tests.test_pipeline import charge, request, understood  # noqa: F401  (re-exported for adapters)

HOSTEL_CHAT, OPS_CHAT = -100001, -999
NOW = datetime.fromisoformat(seed.EVAL_CLOCK)
IDS = {"u1": 1001, "u4": 1004, "a1": 2001, "m1": 3001, "stranger": 4040}


def world(*answers):
    """(conn, agent, toolbox, model calls): the model replies from `answers`, repeating the last one."""
    conn = db.connect()
    seed.build(conn, today=seed.EVAL_TODAY)
    toolbox, asked, script = faults.Toolbox(conn), [], list(answers)

    def model(messages, **params):
        asked.append(messages)
        answer = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(answer, Exception):
            raise answer
        return {"content": json.dumps(answer), "prompt_tokens": 1, "completion_tokens": 1}

    return conn, core.Agent(conn, toolbox, model, "v0"), toolbox, asked


def clock():
    return NOW.astimezone(policy.IST)
