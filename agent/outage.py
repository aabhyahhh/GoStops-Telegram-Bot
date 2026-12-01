"""Messages that could not be read because the model was down [design 1 Dec, part 5].

Each is kept on its request's row. It is retried, oldest first, and runs under the same rules as any message,
on the bookings as they are then. Once a person has it, because it waited too long or was taken back, it is
never run. There is no queue system: this is a column in the log, read by the next retry.
"""

import logging
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from types import SimpleNamespace

from agent import core, db, gate, memory, policy
from agent.replies import say

log = logging.getLogger("gostops.outage")


@dataclass(frozen=True)
class Saved:
    request_id: int
    event: core.Event


def _kept(event: core.Event) -> dict:
    times = {key: getattr(event, key).isoformat() for key in ("sent_at", "received_at")}
    return asdict(event) | times


def _restored(kept: dict) -> core.Event:
    times = {key: datetime.fromisoformat(kept[key]) for key in ("sent_at", "received_at")}
    return core.Event(**kept | times)


def save(conn, request_id: int, event: core.Event) -> None:
    db.update(conn, "requests", request_id, pending={"state": "queued", "event": _kept(event)})


def waiting(conn) -> list[Saved]:
    """Every saved message, oldest first."""
    rows = conn.execute("SELECT id, pending FROM requests WHERE pending IS NOT NULL "
                        "AND json_extract(pending, '$.state') = 'queued' ORDER BY id")  # fmt: skip
    return [Saved(row["id"], _restored(db.decode(row)["pending"]["event"])) for row in rows]


def waiting_here(conn, event: core.Event) -> list[Saved]:
    """The saved messages of this chat."""
    here = (event.group_hostel, event.chat_id)
    return [s for s in waiting(conn) if (s.event.group_hostel, s.event.chat_id) == here]


def clock_time(moment: datetime) -> str:
    return f"{moment.astimezone(policy.IST):%H:%M}"


# --- a new message while others wait -----------------------------------------------------------------------


def before_reading(agent, event, sender, row, devanagari, started) -> "core.Reply | None":
    """What a new message does to the ones waiting, before anything reads it: takes them back, or replaces the
    text of one that was edited. None when it does neither."""
    mine = [s for s in waiting_here(agent.conn, event) if s.event.sender == event.sender]
    if not mine or not policy.belongs(gate.actor_for(agent.conn, sender), event.group_hostel):
        return None
    language = "deva" if devanagari else "english"
    edited = next((s for s in mine if event.kind == "edit" and s.event.message_id == event.message_id), None)
    if policy.takes_back(event.text):
        return _take_back(agent, event, row | {"language": language}, mine, language, started)
    if edited is None:
        return None
    save(agent.conn, edited.request_id, replace(edited.event, text=event.text))
    request_id = db.log_request(agent.conn, **row | {"language": language, "parent_id": edited.request_id})
    log.info("[u%s] replaces the saved text of req #%s", event.update_id, edited.request_id)
    return agent._close(request_id, core.Reply("act", "T0", say(language, "queued.edited")), started)


def _take_back(agent, event, row, mine, language, started):
    """"Do not do it", while it waits: which part they mean cannot be told without the model, so none of
    theirs runs and a person gets all of it."""
    for saved in mine:
        memory.close(agent.conn, saved.request_id, "handed_over")
        db.update(agent.conn, "requests", saved.request_id, outcome="escalated")
    texts = " / ".join([*(s.event.text for s in mine), event.text])
    request_id = db.log_request(agent.conn, **row | {"raw_text": texts, "parent_id": mine[-1].request_id})
    agent._escalate(request_id, replace(event, text=texts), "other", {}, "P2",
                    snapshot=gate.snapshot_of("taken_back", None, None))  # fmt: skip
    log.info("[u%s] takes back %d saved message(s): to a person", event.update_id, len(mine))
    text = "\n".join([say(language, "queued.taken_back"), say(language, "escalated")])
    return agent._close(request_id, core.Reply("escalate", text=text, priority="P2"), started)


def hold(agent, event, row, language, started) -> core.Reply:
    """Save the message and say so."""
    request_id = db.log_request(agent.conn, **row | {"language": language}, flags=["model_unavailable"])
    save(agent.conn, request_id, event)
    log.error("[u%s] req #%s the model is unavailable: saved to be run later", event.update_id, request_id)
    reply = core.Reply("act", "T0", say(language, "queued"))
    return agent._close(request_id, reply, started, outcome="failed")


# --- the retry ----------------------------------------------------------------------------------------------


def _give_up(agent, saved: Saved, now: datetime) -> core.Reply:
    started = time.monotonic()
    memory.close(agent.conn, saved.request_id, "handed_over")
    row = db.get_request(agent.conn, saved.request_id)
    language = row["language"] or "english"
    asked = SimpleNamespace(received_at=now, text=saved.event.text)
    agent._escalate(saved.request_id, asked, "other", {}, "P2",
                    snapshot=gate.snapshot_of("outage", None, None))  # fmt: skip
    log.warning("req #%s waited too long: a person has it, and it will not be run", saved.request_id)
    line = say(language, "queued.gave_up", time=clock_time(saved.event.sent_at))
    reply = core.Reply("escalate", text="\n".join([line, say(language, "escalated")]), priority="P2")
    return agent._close(saved.request_id, reply, started)


def catch_up(agent, now: datetime, incoming: core.Event | None = None):
    """Give (the saved message, the reply to it) for each one dealt with now, oldest first, as soon as it is
    dealt with: whatever breaks later, what has been done has been told. Stops at the first the model still
    cannot read. `incoming` is a message about to be handled: nothing waits in front of a danger message, and
    what the incoming one takes back or edits must not run first."""
    if incoming is not None and policy.SAFETY_WORDS.search(incoming.text):
        return
    for saved in waiting(agent.conn):
        event = saved.event
        if (now - event.sent_at).total_seconds() > policy.GIVE_UP_MINUTES * 60:
            yield event, _give_up(agent, saved, now)
            continue
        if incoming is not None:
            same_chat = (event.group_hostel, event.chat_id) == (incoming.group_hostel, incoming.chat_id)
            if same_chat and incoming.kind == "edit" and event.message_id == incoming.message_id:
                return  # its new text has to be taken in first; what came after it keeps its place
            if same_chat and event.sender == incoming.sender and policy.takes_back(incoming.text):
                continue
        reply = agent.handle(replace(event, received_at=now), saved=saved.request_id)
        if reply is None:  # the model is still down
            return
        memory.close(agent.conn, saved.request_id, "replayed")
        yield event, reply
