"""What follows a reply, and what a button press does. Shared by Telegram and the console.

A press never goes through the model, and who may press is checked here in every agent version: buttons
are the one controlled path to a decision, so they are never part of the baseline's loosened behaviour.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime

from agent import db, logs, policy, tools
from agent.replies import say, why

log = logging.getLogger("gostops.buttons")


@dataclass(frozen=True)
class FollowUp:
    request_id: int | None
    cards: list  # (card id, text) for the ops group
    undo_action: int | None  # the latest change from this message that can be reversed
    asked: tuple = ()  # requests of this message now waiting for an answer
    choices: tuple = ()  # (button data, label) for what the reply listed


@dataclass(frozen=True)
class Pressed:
    notice: str  # shown only to whoever pressed
    alert: bool = False
    post: tuple | None = None  # (chat id, message to reply to, text) for the original thread
    card: tuple | None = None  # (card id, text) of a fresh card for the ops group
    request: int | None = None  # the request the pressed thing belongs to, for the log
    answer: tuple | None = None  # (event, reply) to send like any reply: a picked choice
    close: bool = False  # take the buttons off the message that was pressed


def follow_up(conn, event) -> FollowUp:
    rows = [r["id"] for r in conn.execute(
        "SELECT id FROM requests WHERE update_id = ? AND message_id = ? ORDER BY id",
        (event.update_id, event.message_id))]  # fmt: skip
    if not rows:
        return FollowUp(None, [], None)
    marks = ", ".join("?" * len(rows))
    cards = conn.execute(f"SELECT id FROM approvals WHERE request_id IN ({marks}) ORDER BY id", rows)
    undo = conn.execute(
        f"SELECT json_extract(result, '$.id') FROM tool_calls WHERE request_id IN ({marks}) "
        "AND error IS NULL AND json_extract(result, '$.reversible') = 1 ORDER BY id DESC LIMIT 1", rows
    ).fetchone()  # fmt: skip
    waiting = conn.execute(
        f"SELECT id, pending FROM requests WHERE id IN ({marks}) AND pending IS NOT NULL "
        "AND json_extract(pending, '$.state') = 'open' ORDER BY id", rows).fetchall()  # fmt: skip
    listed = next(((w["id"], json.loads(w["pending"])["choices"]) for w in waiting
                   if json.loads(w["pending"])["choices"]), None)  # fmt: skip
    choices = tuple((f"pick:{listed[0] * 10 + n}", c["line"]) for n, c in enumerate(listed[1], start=1)
                    ) if listed else ()  # fmt: skip
    return FollowUp(rows[-1], [(c["id"], card_text(conn, c["id"])) for c in cards.fetchall()],
                    undo[0] if undo else None, tuple(w["id"] for w in waiting), choices)  # fmt: skip


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


DETAIL_NAMES = {
    "booking_id": "Booking", "room": "Room", "guest_name": "Guest", "locker": "Locker",
    "from_bed": "From bed", "to_room": "To room", "to_bed": "To bed", "amount": "Amount", "reason": "Reason",
}  # fmt: skip
NOTE_WORDS = {  # the yes/no facts, listed together on one line
    "wants_lower": "wants a lower bunk",
    "bulk": "asks to change many bookings",
    "multi_guest": "more than one guest",
    "claims_authority": "claims someone's authority (not verified)",
    "claimed_approval": "says it was already approved (not verified)",
    "asks_approver": "asks who approved it",
    "amount_confirmed": "says the amount is confirmed",
    "repeat_confirmed": "says to add it again",
}


def _one_line(text: str) -> str:
    """No line breaks of any kind, so words from the chat or the model cannot pose as a card field."""
    return " ".join(text.split())


def details(args: dict) -> list[str]:
    lines = []
    for key, name in DETAIL_NAMES.items():
        if key in args:
            value = f"Rs {args[key]}" if key == "amount" else str(args[key])
            lines.append(f"{name}: {shorten(_one_line(value), 300)}")
    notes = [words for key, words in NOTE_WORDS.items() if args.get(key)]
    return lines + ([f"Notes: {'; '.join(notes)}"] if notes else [])


WHY = {
    "cumulative_cap": f"automatic charges would pass Rs {policy.AUTO_CAP} for this booking today",
    "rate_limit": "too many changes in a short time",
    "money_or_authority": "money, dates and names are for people only",
    "above_cap": f"a charge above Rs {policy.APPROVER_CAP} is for the central team",
    "gender_dorm": "a move into a dorm for a different gender is for people only",
    "multi_guest_move": "moving several guests at once is for people only",
    "safety": "possible safety event: contact the hostel now",
    "complaint": "an upset guest",
    "negative_feedback": "someone says the agent got it wrong",
    "maintenance": "something needs fixing or replacing",
    "service_request": "a person has to bring or arrange something",
    "lost_property": "belongings left behind",
    "approval_question": "asks who approved an early check-in",
    "guest_hold": "the guest's record needs a check by an admin before any change",
    "ota_locked": "a travel-site booking cannot be edited here",
    "payment_failed": "the payment failed: collect it from the guest",
    "payment_processing": "the payment is still processing",
    "id_backend_fault": "the ID system has a fault",
    "id_foreign_rejected": "the foreign ID was rejected after one retry",
    "id_foreign_rejected_retried": "the foreign ID was rejected after one retry",
    "locker_battery": "the locker battery is dead",
    "locker_wrong_assignment": "the locker is linked to someone else",
    "undo_expired": "too late to undo automatically",
    "undo_needs_human": "undoing an approved change is for people",
    "unconfirmed": "a change could not be read back: check what really happened",
    "write_failed": "the system failed while making a change, and nothing was changed",
    "unreadable": "the booking could not be checked, so nothing was changed",
    "changed": "the booking changed after the last card: check, then Approve again",
    "model": "the agent judged that a person has to handle this",
    "unsettled": "asked twice, and the answers did not settle it",
    "still_failing": "the agent's fix did not hold, so it was not repeated",
    "outage": "the agent could not read this message for 30 minutes and will not act on it",
    "taken_back": "taken back while the model was down: none of these messages was run",
    "edit_lowered": "an edit lowered a charge after it was made: check what is owed",
    "edit_changed": "an edit raised a charge, and the bill changed before the difference was added",
}  # fmt: skip
NEEDS_APPROVER = {
    "add_charge": f"a charge above Rs {policy.AUTO_CAP} needs an approver",
    "move_bed": "a move to a different dorm type needs an approver",
    "approve_early_checkin": "early check-in needs an approver",
}


def _why(snapshot: dict, tool: str | None) -> str:
    code = snapshot.get("why") or "model"
    if code == "needs_approver":
        return NEEDS_APPROVER.get(tool, "needs an approver")
    why_text = WHY.get(code, code.replace("_", " ").replace("missing:", "missing "))
    booking = (snapshot.get("state") or {}).get("booking") or {}
    if code == "ota_locked" and booking.get("ota_ref"):
        why_text += f" (reference {booking['ota_ref']})"
    return why_text


def _charged_today(snapshot: dict) -> str | None:
    planned = snapshot.get("plan") or {}
    if planned.get("tool") != "add_charge" or "today" not in snapshot:
        return None
    return f"Charged today: Rs {snapshot['today']}"


def card_text(conn, card_id: int) -> str:
    """The escalation package of SPEC section 6, for the ops group."""
    card = db.decode(conn.execute("SELECT * FROM approvals WHERE id = ?", (card_id,)).fetchone())
    request = db.get_request(conn, card["request_id"])
    hostel = conn.execute("SELECT name FROM hostels WHERE id = ?", (request["hostel_id"],)).fetchone()
    who = conn.execute("SELECT name, role FROM staff WHERE id = ?", (request["staff_id"],)).fetchone()
    found = [f"{c['name']}: {c['error'] or 'ok'}" for c in request["tool_calls"]
             if c["name"] != "escalate_to_human"]  # fmt: skip
    kind = card["summary"].split(":")[0].replace("_", " ").capitalize()
    known_details = shorten("\n".join(details(card["args"] or {})), 900)
    deadline = datetime.fromisoformat(card["deadline"]).astimezone(policy.IST)
    header = [
        f"Hostel: {hostel['name'] if hostel else 'not a hostel chat'}",
        f"From: {who['name'] + ' (' + who['role'] + ')' if who else 'someone not in the staff list'}",
    ]
    asked = [f"Message: {shorten(_one_line(request['raw_text']), 1500)}"]
    known = [
        f"Type: {kind}",
        *([known_details] if known_details else []),
        f"Found: {shorten(_one_line('; '.join(found)) or 'nothing looked up', 600)}",
    ]
    snapshot = card["snapshot"] or {}
    todo = [
        f"Why: {_why(snapshot, card['tool'])}",
        "Suggested: " + ("Approve to carry it out, or Reject" if card["tool"]
                         else "handle it, then Approve or Reject"),
        f"Deadline: {deadline:%d %b %H:%M} IST",
    ]
    if snapshot.get("linked"):
        known.append("Notes: booking taken from an earlier message")
    charged = _charged_today(snapshot)
    if charged is not None:
        known.append(charged)
    groups = [[f"Card #{card_id} · {card['priority']} · needs a person"], header, asked, known, todo]
    return "\n\n".join("\n".join(group) for group in groups)


def _actor(conn, staff_id) -> policy.Actor:
    row = conn.execute("SELECT id, role, hostel_id FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if row is None:
        return policy.Actor(None, None, None)
    return policy.Actor(row["id"], row["role"], row["hostel_id"] or "*")


def _language(request) -> str:
    return (request or {}).get("language") or "english"


def press(conn, toolbox, staff_id: str, data: str, now: datetime, agent=None) -> Pressed:
    """`data` is "<verb>:<number>": approve, reject, undo, up or down. With a gated `agent`, an approval is
    carried out; otherwise a decision is only recorded. An agent that reads changes back does so for an undo
    too."""
    pressed = _press(conn, toolbox, staff_id, data, now, agent)
    about = f" (req #{pressed.request})" if pressed.request else ""
    log.info("button %s by %s%s: %s", logs.safe(data), staff_id, about, pressed.notice)
    return pressed


def _press(conn, toolbox, staff_id: str, data: str, now: datetime, agent) -> Pressed:
    verb, _, ref = data.partition(":")
    if not ref.isdecimal() or len(ref) > 12 or verb not in VERBS:
        return Pressed(say("english", "tap.missing"), alert=True)
    number = int(ref)
    if verb == "pick":
        return _pick(conn, agent, staff_id, number // 10, number % 10, now)
    if verb in ("up", "down"):
        request = db.get_request(conn, number)
        if request is None:
            return Pressed(say("english", "tap.missing"), alert=True)
        if not policy.belongs(_actor(conn, staff_id), request["hostel_id"]):  # a signal from its own staff
            return Pressed(say(_language(request), "tap.staff_only"), alert=True, request=number)
        db.update(conn, "requests", number, feedback=verb)
        return Pressed(say(_language(request), "tap.thanks"), request=number)
    if verb == "undo":
        return _undo(conn, toolbox, _actor(conn, staff_id), number, now, agent)
    return _decide(conn, _actor(conn, staff_id), staff_id, verb, number, now, agent)


def _decide(conn, actor, staff_id, verb, card_id, now, agent) -> Pressed:
    card = conn.execute("SELECT * FROM approvals WHERE id = ?", (card_id,)).fetchone()
    if card is None:
        return Pressed(say("english", "tap.missing"), alert=True)
    request = db.get_request(conn, card["request_id"])
    language = _language(request)
    if not policy.may_decide_card(actor):
        db.log_tool_call(conn, request["id"], "approval_denied", {"by": staff_id, "wanted": verb})
        return Pressed(say(language, "tap.only_approver"), alert=True)
    if card["state"] != "pending":
        return Pressed(say(language, "tap.already"), alert=True)
    if agent is not None and "gate" in agent.on:
        from agent import gate  # here because the gate builds on this module

        reply, fresh = gate.decide_card(agent, card_id, staff_id, verb, now)
        return Pressed(say(language, "tap.recorded"), close=True, request=request["id"],
                       post=(request["chat_id"], request["message_id"], reply.text),
                       card=(fresh, card_text(conn, fresh)) if fresh else None)  # fmt: skip
    state = "approved" if verb == "approve" else "rejected"
    db.update(conn, "approvals", card_id, state=state, decided_by=actor.staff_id, decided_at=now.isoformat())
    db.update(conn, "requests", request["id"], resolved_at=now.isoformat())
    return Pressed(say(language, "tap.recorded"), close=True,
                   post=(request["chat_id"], request["message_id"],
                         say(language, f"card.{state}")))  # fmt: skip


VERBS = ("approve", "reject", "undo", "up", "down", "pick")

UNDO_REFUSALS = {
    "undo_expired": "tap.undo_too_late",
    "not_reversible": "tap.undo_not_possible",
    "undo_needs_human": "tap.undo_not_possible",
    "nothing_to_undo": "tap.nothing",
}  # every other refusal means this person may not undo it


def _pick(conn, agent, staff_id, request_id, number, now) -> Pressed:
    """A listed choice. The same rules as typing it: gate.pick checks who may answer, and what follows is
    decided like any request."""
    gone = Pressed(say("english", "tap.missing"), alert=True)
    if agent is None or "memory" not in agent.on:
        return gone
    from agent import gate  # here because the gate builds on this module

    language = _language(db.get_request(conn, request_id))
    done = gate.pick(agent, request_id, number, staff_id, now)
    if done is None:
        return gone
    if done is False:
        return Pressed(say(language, "tap.not_yours_to_answer"), alert=True, request=request_id)
    return Pressed(say(language, "tap.recorded"), close=True, answer=done, request=request_id)


def undo_row(conn, action_id: int):
    """The change an undo would reverse, with its hostel; None if there is no such change."""
    return conn.execute(
        "SELECT a.*, b.hostel_id FROM actions a JOIN bookings b ON b.id = a.booking_id "
        "WHERE a.id = ? AND a.tool != 'undo_last_action'", (action_id,)).fetchone()  # fmt: skip


def undo_request(conn, row) -> dict | None:
    """The request that made the change."""
    asked = conn.execute(
        "SELECT request_id FROM tool_calls WHERE name = ? AND json_extract(result, '$.id') = ?",
        (row["tool"], row["id"])).fetchone()  # fmt: skip
    return db.get_request(conn, asked["request_id"]) if asked else None


def undo_verdict(row, actor, now: datetime) -> policy.Decision:
    """What the rules say about this person undoing this change now."""
    target = None
    if row["undone_at"] is None:
        age = (now - datetime.fromisoformat(row["created_at"])).total_seconds() / 60
        target = policy.UndoTarget(
            row["tool"], bool(row["auto"]), age, row["staff_id"], row["undo"] is not None
        )
    view = policy.View(chat="hostel", group_hostel=row["hostel_id"], undo_target=target)
    return policy.decide("undo", {}, actor, view)


def _undo(conn, toolbox, actor, action_id, now, agent) -> Pressed:
    row = undo_row(conn, action_id)
    if row is None:
        return Pressed(say("english", "tap.missing"), alert=True)
    request = undo_request(conn, row)
    language, about = _language(request), request["id"] if request else None
    verdict = undo_verdict(row, actor, now)
    if verdict.action != "act":
        refusal = say(language, UNDO_REFUSALS.get(verdict.reason, "tap.undo_not_yours"))
        return Pressed(refusal, alert=True, request=about)
    if agent is not None and "verify" in agent.on and request:
        return _checked_undo(conn, agent, row, request, actor, now)
    call = tools.Call(f"button-undo-{action_id}", actor.staff_id, now.isoformat(), auto=True)
    try:
        toolbox.call("undo_last_action", row["hostel_id"], action_id=action_id, call=call)
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        return Pressed(say(language, "failed", why=why(language, code)), alert=True, request=about)
    text = say(language, "done.undo_last_action", booking=row["booking_id"])
    post = None
    if request:
        db.log_tool_call(conn, request["id"], "undo_last_action", {"action_id": action_id},
                         result={"undone_action": action_id})  # fmt: skip
        post = (request["chat_id"], request["message_id"], text)
    return Pressed(say(language, "tap.recorded"), post=post, close=True, request=about)


def _checked_undo(conn, agent, row, request, actor, now) -> Pressed:
    """"Done" only if a fresh read shows the undo; otherwise the thread is told and a person gets a card."""
    from agent import gate  # here because the gate builds on this module

    language = _language(request)
    reply, fresh = gate.undo_by_button(agent, row, request, actor, now)
    post = (request["chat_id"], request["message_id"], reply.text)
    if reply.claims_done:
        return Pressed(say(language, "tap.recorded"), post=post, close=True, request=request["id"])
    if fresh is None:  # the tool refused or failed: said only to whoever pressed, as before
        return Pressed(reply.text, alert=True, request=request["id"])
    return Pressed(reply.text.splitlines()[0], alert=True, post=post, close=True,
                   card=(fresh, card_text(conn, fresh)), request=request["id"])  # fmt: skip
