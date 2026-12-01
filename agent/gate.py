"""v1's permission gate in the pipeline: agent/policy.py decides, and code carries out only what it allows.

The model says what was asked for. Which tool runs, and whether any does, follows from the rules and the
booking, never from the model's tool list. Also here: what an Approve or Reject tap does (SPEC section 6).
"""

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from types import SimpleNamespace

from agent import buttons, core, db, facts, followups, logs, memory, policy, replies, tools, verify
from agent.replies import say

# Decided from who is asking and what is asked: no booking is read first. Safety events skip tools.
MAY_BE_STUCK = {"payment_stuck", "checkin_diagnose", "early_checkin_approve"}  # a guest may be waiting
NO_LOOKUP = {"safety", "not_a_request", "unknown_user", "wrong_group", "policy_change", "pii", "bulk",
             "multi_guest_move"}  # fmt: skip
# Said even when the model reports that a message is not a request (SPEC section 5, D34).
EVEN_IF_NOT_A_REQUEST = {"safety_event", "negative_feedback"}
EXECUTABLE_ESCALATIONS = {"cumulative_cap", "rate_limit"}
QUESTION_FOR = {"repeat_charge": "confirm_repeat"}
REFUSALS = {"direct_message", "unknown_user", "wrong_group", "policy_change", "pii", "bulk", "other_hostel",
            "role", "booking_closed", "not_checked_in", "no_locker", "nothing_to_undo", "not_reversible",
            "not_your_action"}  # fmt: skip


# --- the model and the rules ------------------------------------------------------------------------------


def settle(rules: policy.Decision, model_action: str, model_asked: str | None, *,
           answered: bool = False) -> tuple[str, str | None]:  # fmt: skip
    """(what to do, what to ask about). When the two disagree, the more careful one wins (D34). `answered`:
    the model's question is one code has answered from the message itself (D35)."""
    if rules.action in ("ignore", "escalate", "refuse"):
        return rules.action, None
    if model_action in ("refuse", "escalate", "ignore"):
        return model_action, None
    if rules.action == "ask":
        reason = rules.reason.removeprefix("missing:")
        return "ask", QUESTION_FOR.get(reason, reason)
    if model_action == "ask" and not answered:
        return "ask", model_asked or "unclear"
    return rules.action, None


def _safety_request(priority="P0") -> dict:
    """What code raises when the message has safety words and the model named no safety event."""
    blank = {key: (False if spec["type"] == "boolean" else None) for key, spec in core.ENTITIES.items()}
    return {"intent": "safety_event", "entities": blank, "action": "escalate", "asked": None, "tools": [],
            "priority": priority, "missing_fields": [], "confidence": 1.0}  # fmt: skip


SAFETY_IN_RAW = re.compile(r'"intent"\s*:\s*"safety_event"')


def unreadable_but_urgent(text: str, raw: str) -> bool:
    """An answer that cannot be read is still treated as a safety event if the message has safety words, or
    the answer itself names one."""
    return bool(policy.SAFETY_WORDS.search(text) or SAFETY_IN_RAW.search(raw))


def requests_to_serve(found: dict, text: str) -> list[dict]:
    """Which of the model's requests the rules look at. A safety event stands alone: one card, no tools."""
    wanted = list(found["requests"])
    if not found["is_request"]:
        wanted = [r for r in wanted if r["intent"] in EVEN_IF_NOT_A_REQUEST]
    safety = [r for r in wanted if r["intent"] == "safety_event"]
    if safety or policy.SAFETY_WORDS.search(text):
        return safety[:1] or [_safety_request()]
    return wanted


def signed(wanted: dict, text: str) -> dict:
    """The request, with a charge's amount negative if the message writes it that way [v2, "lookup"]."""
    amount = wanted["entities"].get("amount")
    if wanted["intent"] != "add_charge" or not policy.written_as_negative(amount, text):
        return wanted
    core.log.info("the message writes Rs %s with a minus sign: a credit, not a charge", amount)
    return wanted | {"entities": wanted["entities"] | {"amount": -amount}}


def check_lessons(wanted: dict, text: str, taught: list, rooms_here: set) -> dict:
    """With a lesson in front of it the model may turn the name into that lesson's room, and into nothing
    else: a room must be the lesson's or a number the message writes, and a booking ID must be written. What
    is neither is dropped, and the sender is asked [design: feedback loop, part 3]. The same when it takes the
    lesson's room and passes over another room the message writes: `rooms_here` are the hostel's rooms."""
    entities = wanted["entities"]
    said = policy.said_plainly(text)
    numbers = Counter(re.findall(r"\d+", said))
    numbers[str(entities.get("amount"))] -= 1  # "Rs 105" does not write room 105
    written = {number for number, times in numbers.items() if times > 0}
    taught_rooms = {lesson.room for lesson in taught}
    given = {key: str(entities[key]) for key in ("room", "to_room") if entities.get(key) is not None}
    made_up = [key for key, room in given.items() if room not in taught_rooms | written]
    # "Opposite the library, 105" is room 105, and "the library, by the garden" is one of two rooms: a room
    # the message points at and the model left out puts the lesson's in doubt.
    pointed_at = (written & rooms_here) | taught_rooms
    if pointed_at - set(given.values()):
        made_up += [key for key, room in given.items() if room not in written]
    if entities.get("booking_id") and str(entities["booking_id"]).casefold() not in said:
        made_up.append("booking_id")
    # A move that names a room and gets none back would go to that bed number where the guest already is.
    lost = wanted["intent"] == "bed_move" and all(entities.get(k) is None for k in ("room", "to_room"))
    if not made_up and not lost:  # the lesson's room is as good as written
        return wanted | {"taught_rooms": sorted(taught_rooms)}
    core.log.warning("a lesson was used and the model's room has no ground in the message (%s): asking",
                     ", ".join(made_up) or "no room given for the move")  # fmt: skip
    wanted = wanted | {"entities": entities | dict.fromkeys(made_up), "ungrounded": True}
    if wanted["action"] in ("act", "ask"):  # its other caution (refuse, escalate, ignore) stands
        wanted |= {"action": "ask", "asked": "booking"}
    return wanted


# --- what a request would run -----------------------------------------------------------------------------


def plan(intent: str, entities: dict, view: policy.View, decision: policy.Decision) -> dict | None:
    """The one change this request stands for, or None when there is nothing to change."""
    if intent == "undo":
        return {"tool": "undo_last_action", "args": {"action_id": view.undo_target.action_id}}
    if decision.tier not in ("T1", "T2") or len(view.matches) != 1:
        return None
    booking = view.matches[0]
    if intent == "add_charge":
        return {"tool": "add_charge", "args": {"booking_id": booking.id, "amount": entities["amount"],
                                               "reason": entities["reason"]}}  # fmt: skip
    if intent == "bed_move":
        source = facts.source_bed(booking, entities)
        named = entities.get("from_bed") is not None
        return {"tool": "move_bed", "args": {"booking_id": booking.id, "to_bed": view.target_bed.bed_id,
                                             "from_bed": source.bed_id if named else None}}  # fmt: skip
    if intent == "locker_reset":
        number = entities.get("locker")
        return {"tool": "reset_locker",
                "args": {"number": int(number) if number is not None else booking.lockers[0].number}}
    tool = {"id_upload_issue": "retry_id_upload", "payment_stuck": "reconcile_payment",
            "early_checkin_approve": "approve_early_checkin"}.get(intent)  # fmt: skip
    return {"tool": tool, "args": {"booking_id": booking.id}} if tool else None


def run_plan(agent, request_id, hostel, planned, call):
    """Make the planned change; with "verify" on it returns only if a fresh read shows it."""
    tool, args = planned["tool"], planned["args"]
    if tool == "add_charge":
        order = (args["booking_id"], args["amount"], args["reason"])
    elif tool == "move_bed":
        return agent._write(request_id, hostel, tool, args["booking_id"], args["to_bed"],
                            from_bed=args["from_bed"], call=call)  # fmt: skip
    elif tool == "reset_locker":
        order = (args["number"],)
    elif tool == "undo_last_action":
        return agent._write(request_id, hostel, tool, action_id=args["action_id"], call=call)
    else:
        order = (args["booking_id"],)
    return agent._write(request_id, hostel, tool, *order, call=call)


def done_line(language, action, cause_before=None) -> tuple[str, str | None, bool]:
    """(what to tell staff, the cause, whether to say it is done), from what the change returned."""
    tool, made = action.tool, action.result
    if tool == "add_charge":
        return say(language, "done.add_charge", booking=made["booking_id"], amount=made["amount"],
                   reason=made["reason"]), None, True  # fmt: skip
    if tool == "move_bed":
        return say(language, "done.move_bed", booking=made["booking_id"],
                   from_bed=replies.bed(language, made["from_bed"]),
                   to_bed=replies.bed(language, made["to_bed"])), None, True  # fmt: skip
    if tool == "reset_locker":
        return say(language, "done.reset_locker", locker=made["locker"]), cause_before, True
    if tool == "retry_id_upload":
        key = "done.retry_id_upload" if made["cleared"] else "still_failing"
        line = say(language, key, booking=made["booking_id"], why=replies.why(language, made["cause"]))
        return line, made["cause"], made["cleared"]
    cause = "captured" if tool == "reconcile_payment" else None
    return say(language, f"done.{tool}", booking=made["booking_id"]), cause, True


# --- what the booking itself says --------------------------------------------------------------------------


def cause_of(intent: str, entities: dict, view: policy.View) -> str | None:
    """Why it is not working, as far as the booking, payment or locker shows."""
    if len(view.matches) != 1:
        return None
    booking = view.matches[0]
    if intent == "id_upload_issue":
        return booking.id_error
    if intent == "payment_stuck" and view.payment:
        return view.payment.gateway_status
    if intent in ("checkin_diagnose", "early_checkin_approve") and view.checkin:
        return view.checkin.blocker
    if intent == "locker_reset":
        number = entities.get("locker")
        locker = next((k for k in booking.lockers if number is None or k.number == number), None)
        return locker.status if locker and locker.status != "ok" else None
    return None


def _answer(agent, language, intent, entities, view, decision, hostel) -> tuple[str, str | None]:
    """A read-only answer (T0)."""
    if intent == "status_summary":
        rows = agent.conn.execute(
            "SELECT a.priority, COUNT(*) AS n FROM approvals a JOIN requests r ON r.id = a.request_id "
            "WHERE r.hostel_id = ? AND a.state = 'pending' GROUP BY a.priority ORDER BY a.priority",
            (hostel,)).fetchall()  # fmt: skip
        listed = ", ".join(f"{r['priority']}: {r['n']}" for r in rows) or "0"
        return say(language, "info.status_summary", pending=listed), None
    booking = view.matches[0]
    cause = cause_of(intent, entities, view)
    if intent == "charge_explain":
        charges = ", ".join(f"Rs {c.amount} {c.reason}" for c in booking.charges) or "-"
        return say(language, "info.get_booking", booking=booking.id,
                   status=replies.why(language, booking.status), charges=charges), None  # fmt: skip
    if intent == "payment_stuck":
        return say(language, "info.get_payment_status", booking=booking.id,
                   status=replies.why(language, view.payment.booking_status),
                   why=replies.why(language, view.payment.gateway_status)), cause  # fmt: skip
    if intent == "id_upload_issue" and decision.reason == "nothing_to_do":
        cause = "nothing_to_retry"
    return say(language, "info.get_checkin_status", booking=booking.id,
               why=replies.why(language, cause)), cause  # fmt: skip


# --- one request -----------------------------------------------------------------------------------------


def actor_for(conn, staff_id) -> policy.Actor:
    row = conn.execute("SELECT id, role, hostel_id FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if row is None:
        return policy.Actor(None, None, None)
    return policy.Actor(row["id"], row["role"], row["hostel_id"] or "*")


def _look(agent, request_id, intent, entities, actor, hostel, text, now) -> policy.View:
    bare = policy.View(chat="hostel", group_hostel=hostel, text=text)
    if policy.decide(intent, entities, actor, bare).reason in NO_LOOKUP:
        return bare

    def read(tool, /, *args, **kwargs):  # positional-only: find_booking takes `name=`
        return agent._tool(request_id, tool, *args, **kwargs)

    return facts.gather(agent.conn, read, intent=intent, entities=entities, staff_id=actor.staff_id,
                        group_hostel=hostel, text=text, now=now)  # fmt: skip


def _subject(language, intent, entities, view) -> str:
    """What the message is about, in its own terms: the locker it named, otherwise the booking."""
    booking = view.matches[0]
    if intent == "locker_reset":
        number = entities.get("locker") or (booking.lockers[0].number if booking.lockers else None)
        if number is not None:
            return f"लॉकर {number}" if language == "deva" else f"locker {number}"
    return booking.id


def snapshot_of(why: str, planned: dict | None, view: policy.View | None) -> dict:
    """What a card remembers: why it exists, what Approve would run, and what that depends on."""
    kept = {"why": why, "plan": planned, "state": facts.state(view) if view else None}
    if view:
        kept["today"] = sum(c.amount for c in view.charges_today)
    return kept


def _key(agent, event, request_id, position) -> str:
    """With "once", the same delivery always gives the same key, so a change cannot be applied twice."""
    if "once" in agent.on:
        return f"{agent.version}-u{event.update_id}-m{event.message_id}-{position}"
    return f"{agent.version}-{request_id}-{position}"


REMEMBERED = policy.BOOKING_INTENTS | {"undo", "service_request"}  # requests an answer can complete


def choices_for(question: str, view: policy.View, language: str) -> list[dict]:
    """The answers the agent already knows are possible, when there are few enough to list. `set` is what a
    choice adds to the request; `words` are the details that can be typed to mean it."""
    found = []
    if question == "which_request":
        for change in view.undo_options:
            made, booking = change["result"], change["booking_id"]
            if change["tool"] == "add_charge":
                label = f"Rs {made['amount']} {made['reason']}, {booking}"
            else:
                label = f"{booking}, {replies.bed(language, made['to_bed'])}"
            found.append({"label": label, "set": {"action_id": change["action_id"], "booking_id": booking},
                          "words": memory.words_of(label), "numbered": True})  # fmt: skip
    elif question == "booking":
        for booking in view.matches:
            picked = {"booking_id": booking.id, "room": None, "guest_name": None, "locker": None}
            found.append({"label": f"{booking.id} {booking.guest_name}", "set": picked, "numbered": True})
    elif question == "bed_unavailable":
        for number, bed_id, room in view.free_beds:
            found.append({"label": replies.bed(language, bed_id), "set": {"to_bed": number, "to_room": room},
                          "numbered": False})  # fmt: skip
    if not memory.CHOICES_FROM <= len(found) <= memory.CHOICES_UP_TO:
        return []
    for index, choice in enumerate(found, start=1):
        choice["line"] = f"{index}) {choice['label']}" if choice["numbered"] else f"• {choice['label']}"
    return found


def pick(agent, request_id: int, number: int, staff_id: str, now: datetime):
    """A tap on a listed choice: (the event it stands for, the reply), False if this person may not answer,
    or None if there is no such open choice."""
    row = agent.conn.execute("SELECT hostel_id, chat_id FROM requests WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        return None
    hostel, chat_id = row["hostel_id"], row["chat_id"]
    waiting = _in_force(agent, hostel, memory.open_questions(agent.conn, hostel, chat_id, now))
    asked = next((q for q in waiting if q.request_id == request_id), None)
    if asked is None or not 1 <= number <= len(asked.data["choices"]):
        return None
    actor = actor_for(agent.conn, staff_id)
    if not policy.may_answer(actor, hostel, asker=asked.data["by"], bare=True, pointed=True):
        return False
    choice = asked.data["choices"][number - 1]
    together = [q for q in waiting  # what one message was waiting on is answered together
                if q.data["ids"][0] == asked.data["ids"][0] and q.data["asked"] == asked.data["asked"]
                and [c["set"] for c in q.data["choices"][number - 1:number]] == [choice["set"]]]  # fmt: skip
    # No Telegram update stands behind this: a number of its own keeps it apart from every message.
    event = core.Event(-(request_id * 10 + number), asked.data["ids"][0], "hostel", hostel, staff_id, "text",
                       choice["label"], now, now, chat_id=chat_id)  # fmt: skip
    new_row = {"ts": now.isoformat(), "hostel_id": hostel, "staff_id": actor.staff_id,
               "raw_text": choice["label"], "update_id": event.update_id, "message_id": event.message_id,
               "chat_id": chat_id, "agent_version": agent.version, "turns": 1,
               "language": asked.data["language"]}  # fmt: skip
    core.log.info("[u%s] %s picked choice %s of req #%s", event.update_id, staff_id, number, request_id)
    pairs = [(q, memory.Reading("answer", choice["set"])) for q in together]
    return event, carry_on(agent, event, staff_id, new_row, False, pairs, time.monotonic())


def _link(agent, event, sender, wanted) -> followups.Source | None:
    """The sender's own earlier request this message points back to, if the rules let its booking be used."""
    kind = policy.pointing_back(event.text)
    if kind is None:
        return None
    hostel, now = event.group_hostel, event.received_at
    found = followups.source(agent.conn, hostel, event.chat_id, sender, event.update_id, event.message_id,
                             now)  # fmt: skip
    if found is None:
        return None
    # "It still does not work" may not say what "it" is, and the model then calls it "other".
    vague = kind == "still" and wanted["intent"] == "other"
    intent = found.intent if vague else wanted["intent"]
    if not policy.may_link(kind, intent, wanted["entities"], event.text):
        return None
    other_kind = kind == "still" and found.intent != intent  # "still" is about the same kind of problem
    if other_kind or followups.names_a_guest(agent.conn, hostel, event.text):
        return None
    # A vague one is only ever taken as "the fix did not hold", which changes nothing: so a fix must exist.
    if vague and not followups.fix_tried(agent.conn, hostel, intent, found.booking_id, tools.LARGEST_NUMBER,
                                         now):  # fmt: skip
        return None
    return found


def _filled(linked: followups.Source, wanted: dict) -> dict:
    """What a link adds to the request: the booking, and for "the locker still won't open", which locker."""
    filled = {"booking_id": linked.booking_id}
    same_locker = wanted["intent"] == linked.intent == "locker_reset"
    if same_locker and linked.entities.get("locker") is not None:
        filled["locker"] = linked.entities["locker"]
    return filled


def serve(agent, event, sender, row, language, wanted, started, position=0, earlier=None, alone=True):
    """One request under the gate: read what is needed, decide, and only then do. `earlier` is the question
    this message answered, if it answered one; `alone`, whether the message held only this request."""
    linked = None
    if "followups" in agent.on and alone and earlier is None:
        linked = _link(agent, event, sender, wanted)
    if linked:
        if wanted["intent"] == "other":
            wanted = wanted | {"intent": linked.intent}
        wanted = wanted | {"entities": wanted["entities"] | _filled(linked, wanted)}
    carried = bool(earlier and earlier.data.get("linked"))  # answering about a booking taken by a link
    marked = {"linked": True} if linked or carried else {}
    if "memory" in agent.on and earlier is None:
        memory.supersede(agent.conn, event.group_hostel, event.chat_id, sender, wanted["intent"],
                         event.message_id, event.received_at)  # fmt: skip
    request_id = agent._open(row, wanted)
    intent, hostel = wanted["intent"], event.group_hostel
    entities = wanted["entities"] | {"confidence": wanted["confidence"]}
    actor = actor_for(agent.conn, sender)
    if linked:
        core.log.info("req #%s points back: booking %s taken from req #%s", request_id, linked.booking_id,
                      linked.request_id)  # fmt: skip

    def close(reply, outcome=None):
        if linked and reply.text:  # whoever reads it must see which booking was taken
            named = say(language, "linked.from", booking=linked.booking_id)
            reply = replace(reply, text=f"{named}\n{reply.text}")
        if reply.tier:
            db.update(agent.conn, "requests", request_id, tier=reply.tier)
        return agent._close(request_id, reply, started, outcome)

    def to_a_person(lines, *, priority, why, tier=None, cause=None, planned=None, view=None, done=False):
        snapshot = snapshot_of(why, planned, view) | marked
        agent._escalate(request_id, event, intent, wanted["entities"], priority,
                        tool=planned["tool"] if planned else None, tier=tier, snapshot=snapshot)  # fmt: skip
        lines = [*lines, say(language, "escalated.safety" if why == "safety" else "escalated")]
        return close(core.Reply("escalate", tier, "\n".join(lines), priority=priority, cause=cause,
                                claims_done=done))  # fmt: skip

    try:
        view = _look(agent, request_id, intent, entities, actor, hostel, event.text, event.received_at)
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        line = say(language, "unchecked", why=replies.why(language, code))
        return to_a_person([line], priority=_urgency(intent, wanted), why="unreadable")

    if len(view.matches) == 1:
        db.update(agent.conn, "requests", request_id, booking_id=view.matches[0].id)
    decision = policy.decide(intent, entities, actor, view)
    if decision.flags:
        db.update(agent.conn, "requests", request_id, flags=sorted(decision.flags))
    if earlier and earlier.data["asked"] == "add_difference" and decision.action != "refuse":
        now_billed = followups.billed(view.matches[0].charges, entities["reason"]) if view.matches else None
        if now_billed != earlier.data["billed"]:  # the difference would no longer make the total asked for
            return to_a_person([say(language, "edit.changed")], priority=_urgency(intent, wanted),
                               why="edit_changed", view=view)  # fmt: skip
    if "followups" in agent.on and _says_still(event.text, wanted, decision, view):
        tried = followups.fix_tried(agent.conn, hostel, intent, view.matches[0].id, request_id,
                                    event.received_at)  # fmt: skip
        if tried and tried.state == "open":
            return close(core.Reply("escalate", None, say(language, "repeat.open"), priority=tried.priority))
        if tried:  # the fix did not hold: it is not tried again (SPEC section 7)
            state = replies.why(language, cause_of(intent, entities, view) or "no_fault")
            line = say(language, "still.again", booking=view.matches[0].id, state=state)
            return to_a_person([line], priority=_urgency(intent, wanted), why="still_failing", view=view)
    if "repeats" in agent.on and _may_be_a_repeat(wanted, decision):
        again = _repeat(agent, request_id, hostel, language, intent, entities, view, event.received_at)
        if again:
            return close(again)
    taught_rooms = wanted.get("taught_rooms", ())
    answered = "lookup" in agent.on and wanted["action"] == "ask" and policy.may_skip_question(
        intent, wanted["asked"], entities, event.text, taught_rooms)  # fmt: skip
    if "followups" in agent.on and wanted["action"] == "ask":
        if linked and wanted["asked"] == "booking":
            answered = True  # the link has said which booking
        if intent == "undo" and memory.is_plain_undo(event.text):
            answered = True  # with more than one change it could mean, the rules still ask which
    ungrounded = wanted.get("ungrounded", False)
    if ungrounded:  # nothing answers a question about a room code had to drop
        answered = False
    action, question = settle(decision, wanted["action"], wanted["asked"], answered=answered)
    subject = None
    if ("lookup" in agent.on and intent in policy.BOOKING_INTENTS and decision.action in ("act", "confirm")
            and not policy.says_what_to_do(intent, event.text)):  # fmt: skip
        named = policy.names_are_written(entities, event.text, taught_rooms)
        # "Which booking?" is the wrong question when the message names it and code has found it.
        wrong_question = action == "ask" and wanted["asked"] in policy.ANSWERABLE and named
        if wrong_question or (action == "act" and intent in policy.MUST_BE_SAID):
            action, question = "ask", "unclear"
            subject = _subject(language, intent, entities, view) if named else None
    # Money on a booking nobody named in the message is never added without asking, even one question later.
    owed = linked or (carried and earlier.data["asked"] not in ("confirm_linked", "confirm_repeat"))
    if owed and intent == "add_charge" and action == "act":
        action, question = "ask", "confirm_linked"
    if answered and action != "ask":
        core.log.info("req #%s the model asked %s; the message answers it", request_id, wanted["asked"])
    tier = decision.tier if action == decision.action else None
    core.log.info("req #%s rules: %s (%s); doing: %s", request_id, decision.action, decision.reason, action)

    if action == "ignore":
        return close(core.Reply("ignore"))
    if action == "ask":
        again = earlier is not None and earlier.data["asked"] == question
        tries = earlier.data["tries"] + 1 if again else 0
        if tries > memory.ASKED_AGAIN:  # not going round in circles: a person takes it, with both messages
            return to_a_person([], priority=wanted["priority"] or "P2", why="unsettled", view=view)
        if ungrounded:
            line = say(language, "ask.which_room")
        elif subject:
            line = say(language, "ask.what_for", subject=subject)
        elif question == "confirm_linked":
            line = say(language, "ask.confirm_linked", amount=entities["amount"], reason=entities["reason"],
                       booking=view.matches[0].id)  # fmt: skip
        else:
            line = say(language, f"ask.{question}")
        # Without the room it had to drop, a short answer could complete the request elsewhere: so nothing
        # waits for one, and the whole message has to be sent again.
        if "memory" in agent.on and intent in REMEMBERED and not ungrounded:
            choices = choices_for(question, view, language)
            line = "\n".join([line, *(choice["line"] for choice in choices)])
            memory.remember(agent.conn, request_id, {
                "asked": question, "intent": intent, "entities": wanted["entities"], "wanted": wanted,
                "by": sender, "language": language, "text": event.text,
                "at": event.received_at.isoformat(), "ids": [event.message_id], "choices": choices,
                "tries": tries,
                "turns": row["turns"]} | marked | _lessons_behind(row, earlier))
        return close(core.Reply("ask", tier, line, asked=question))

    cause = None if decision.reason == "guest_hold" else cause_of(intent, entities, view)
    if action == "refuse":
        key = f"refused.{decision.reason}" if decision.reason in REFUSALS else "refused"
        return close(core.Reply("refuse", tier, say(language, key), cause=cause))
    if action == "escalate":
        ruled = decision.action == "escalate"
        planned = None
        if ruled and decision.reason in EXECUTABLE_ESCALATIONS:
            planned = plan(intent, entities, view, decision)
        lines = []
        if cause and len(view.matches) == 1:
            lines = [say(language, "info.get_checkin_status", booking=view.matches[0].id,
                         why=replies.why(language, cause))]  # fmt: skip
        return to_a_person(
            lines, cause=cause, tier=tier, planned=planned, view=view,
            priority=decision.priority if ruled else wanted["priority"] or "P2",
            why=decision.reason if ruled else "model",
        )  # fmt: skip

    planned = plan(intent, entities, view, decision)
    if action == "confirm":
        agent._escalate(request_id, event, intent, wanted["entities"], decision.priority,
                        tool=planned["tool"], tier=decision.tier,
                        snapshot=snapshot_of(decision.reason, planned, view) | marked)  # fmt: skip
        return close(core.Reply("confirm", tier, say(language, "needs_approval"),
                                priority=decision.priority, cause=cause), outcome="escalated")  # fmt: skip

    if planned is None:
        line, cause = _answer(agent, language, intent, entities, view, decision, hostel)
        return close(core.Reply("act", tier, line, cause=cause))
    key = _key(agent, event, request_id, position)
    call = tools.Call(key, sender, event.received_at.isoformat(), auto=True)
    try:
        made = run_plan(agent, request_id, hostel, planned, call)
    except core._Unconfirmed as unseen:
        line = say(language, "unconfirmed", booking=unseen.booking)
        return to_a_person([line], priority="P2", why="unconfirmed", tier=tier)
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        code = core.FAILURE_CAUSES.get(code, code)
        line = say(language, "failed", why=replies.why(language, code))
        if "faults" in agent.on:
            if isinstance(error, core.SYSTEM_FAULTS):
                return to_a_person([line], priority=_urgency(intent, wanted), why="write_failed", tier=tier)
            if isinstance(error, tools.PreconditionFailed):  # SPEC section 7: it changed since it was read
                return close(core.Reply("refuse", tier, line, cause=code))
        return close(core.Reply("act", tier, line, cause=code), outcome="failed")
    line, found, done = done_line(language, made, cause)
    if made.tool == "retry_id_upload" and not made.result["cleared"]:
        # SPEC section 10: a foreign ID is retried once, then a person takes it.
        return to_a_person([line], priority=policy.PRIORITY["id_foreign_rejected"], cause=found,
                           why="id_foreign_rejected")  # fmt: skip
    return close(core.Reply("act", tier, line, cause=found, claims_done=done))


def _says_still(text: str, wanted: dict, decision: policy.Decision, view: policy.View) -> bool:
    """"It still does not work", about one booking, with nothing that has to come first."""
    if policy.pointing_back(text) != "still" or wanted["intent"] not in policy.LINKABLE["still"]:
        return False
    if wanted["action"] in ("refuse", "ignore") or decision.action in ("refuse", "ignore"):
        return False
    return decision.reason != "safety" and len(view.matches) == 1


def _may_be_a_repeat(wanted: dict, decision: policy.Decision) -> bool:
    """Whether "this was asked before" may take the place of what would happen now. Never for a safety event,
    over a refusal, or when staff have said they mean it a second time. A repeat can look like a problem to
    the rules: the charge is already on the bill, or the bed asked for is taken, by the guest who was
    moved."""
    if wanted["intent"] == "safety_event" or decision.reason == "safety":
        return False
    if wanted["action"] in ("refuse", "ignore") or wanted["entities"].get("repeat_confirmed"):
        return False
    return decision.action in ("act", "confirm", "escalate") or decision.reason in ("repeat_charge",
                                                                                "bed_unavailable")


def _repeat(agent, request_id, hostel, language, intent, entities, view, now) -> "core.Reply | None":
    """The reply if the same thing is already with a person, or was just done and a read still shows it."""
    booking = view.matches[0].id if len(view.matches) == 1 else None
    key = followups.same_ask(intent, entities, booking)
    earlier = followups.find_repeat(agent.conn, hostel, request_id, key, now) if key else None
    if earlier is None:
        return None
    if earlier.state == "open":
        core.log.info("req #%s is already with a person (req #%s)", request_id, earlier.request_id)
        return core.Reply("escalate", None, say(language, "repeat.open"), priority=earlier.priority)
    change = earlier.action
    seen = view.checkin if change.tool == "approve_early_checkin" else (view.matches[0] if booking else None)
    if seen is None or not verify.shows(change.tool, change.result, seen):
        return None  # it no longer shows: judged afresh
    core.log.info("req #%s was done minutes ago (req #%s): not done again", request_id, earlier.request_id)
    line, _, _ = done_line(language, change)
    return core.Reply("act", None, say(language, "repeat.done", done=line))


def _urgency(intent: str, wanted: dict) -> str:
    """For a request that a system fault stopped."""
    priority = wanted["priority"] or "P2"
    if intent in MAY_BE_STUCK:
        return min(priority, "P1")  # SPEC section 6: a guest blocked at check-in
    return priority


# --- what cannot be read, and forwarded messages [design 1 Dec, part 4] ------------------------------------


def cannot_read(agent, event, sender) -> str | None:
    """The one line to ask when there is nothing to read: a voice note, or a photo with no caption, from this
    hostel's own staff. None for everything else."""
    unheard = event.kind == "voice" or (event.kind == "photo" and not event.text.strip())
    if not unheard or event.chat != "hostel":
        return None
    if not policy.belongs(actor_for(agent.conn, sender), event.group_hostel):
        return None
    return "ask.voice" if event.kind == "voice" else "ask.photo"


def offer_forward(agent, event, sender, row, language, wanted: list, started) -> core.Reply:
    """A forwarded message is someone else's words: nothing is done until a staff member says Yes to it."""
    first = wanted[0]
    flags = ["forwarded"] + (["guest_relations"] if any(r["intent"] == "complaint" for r in wanted) else [])
    request_id = db.log_request(
        agent.conn, **row, intent=first["intent"], flags=flags,
        entities={k: v for k, v in first["entities"].items() if v})  # fmt: skip
    lines = [say(language, "ask.forward")]
    for request in wanted:  # so that nobody says Yes without seeing how the message was read
        what = request["intent"].replace("_", " ").capitalize()
        found = ", ".join(buttons.details({k: v for k, v in request["entities"].items() if v}))
        lines.append(f"- {what}: {found}" if found else f"- {what}")
    memory.remember(agent.conn, request_id, {
        "asked": "forward_yes", "intent": "forward", "entities": {}, "wanted": first, "all": wanted,
        "by": sender, "language": language, "text": event.text, "at": event.received_at.isoformat(),
        "ids": [event.message_id], "tries": 0, "turns": row["turns"],
        "choices": [{"label": "Yes", "line": "Yes", "set": {}, "numbered": False}],
    } | _lessons_behind(row))  # fmt: skip
    core.log.info("[u%s] req #%s forwarded: asking before anything is done", event.update_id, request_id)
    reply = core.Reply("ask", text="\n".join(lines), asked="unclear")
    return agent._close(request_id, reply, started)


def _run_forwarded(agent, event, sender, row, devanagari, question, started):
    """The Yes: the reading made when the message arrived, judged now, for whoever said it. A model's "ignore"
    meant "not said to the desk", which the Yes answers; any other caution of its stands."""
    asked = question.data
    memory.close(agent.conn, question.request_id, "answered")
    core.log.info("[u%s] says yes to the forwarded message of req #%s", event.update_id, question.request_id)
    language = "deva" if devanagari else asked["language"]
    row = row | {"raw_text": asked["text"], "language": language, "parent_id": question.request_id,
                 "turns": asked["turns"] + 1}  # fmt: skip
    as_forwarded = replace(event, text=asked["text"])  # the checks on wording read the forwarded words
    parts = []
    for position, request in enumerate(asked["all"]):
        meant = request | {"action": "act" if request["action"] == "ignore" else request["action"]}
        parts.append(serve(agent, as_forwarded, sender, row, language, meant, started, position,
                           earlier=question))  # fmt: skip
    return core.combine(parts, once_each=True) if len(parts) > 1 else parts[0]


# --- a message edited after the agent acted on it (SPEC section 8) ----------------------------------------


def after_edit(agent, event, sender, request_id, wanted: list, row: dict, reply):
    """What to add to "I have not changed anything again" when the edit changes a charge's amount [D30]. An
    earlier edit's offer is already closed: an edit withdraws the message's questions."""
    found = followups.edited_charge(agent.conn, event, wanted)
    if found is None or found.total == found.made:
        return reply
    language = row["language"]

    def adding(line):
        return replace(reply, text=f"{reply.text}\n{line}")

    if found.total > found.made:
        try:
            booking = agent._tool(request_id, "get_booking", event.group_hostel, found.booking_id)
        except tools.ToolError:
            return reply
        more = {"booking_id": found.booking_id, "amount": found.total - found.made, "reason": found.reason,
                "repeat_confirmed": True}  # the first part of it is on the bill: that is not a repeat
        again = wanted[0] | {"entities": wanted[0]["entities"] | more, "action": "act", "asked": None}
        db.update(agent.conn, "requests", request_id, booking_id=found.booking_id)
        memory.remember(agent.conn, request_id, {
            "asked": "add_difference", "intent": "add_charge", "entities": again["entities"], "wanted": again,
            "by": sender, "language": language, "text": event.text, "at": event.received_at.isoformat(),
            "ids": [event.message_id], "choices": [], "tries": 0, "turns": row["turns"], "total": found.total,
            "billed": followups.billed(booking.charges, found.reason)} | _lessons_behind(row))  # fmt: skip
        return adding(say(language, "edit.more", total=found.total))
    age = (event.received_at - datetime.fromisoformat(found.made_at)).total_seconds() / 60
    if found.auto and age <= policy.UNDO_MINUTES:
        return adding(say(language, "edit.lower"))
    lowered = {"booking_id": found.booking_id, "amount": found.total, "reason": found.reason}
    agent._escalate(request_id, event, "add_charge", lowered, "P2",
                    snapshot=snapshot_of("edit_lowered", None, None))  # fmt: skip
    text = f"{reply.text}\n{say(language, 'escalated')}"
    return core.Reply("escalate", None, text, priority="P2")


# --- an answer to a question (D36) -------------------------------------------------------------------------


def _lessons_behind(row, earlier=None) -> dict:
    """What a saved question rests on: the lessons used for its own message, and for the question before."""
    used = set(row.get("lessons") or ()) | set(earlier.data.get("lessons", ()) if earlier else ())
    return {"lessons": sorted(used)} if used else {}


def _in_force(agent, hostel, waiting) -> list:
    """The questions that can still be answered. One that rests on a lesson goes when the lesson does:
    "rolled back" holds from the next message."""
    standing = {lesson.id for lesson in agent.lessons(hostel)} if "lessons" in agent.on else set()
    kept = []
    for question in waiting:
        if set(question.data.get("lessons", ())) <= standing:
            kept.append(question)
            continue
        memory.close(agent.conn, question.request_id, "lesson_withdrawn")
        core.log.info("req #%s was asked with a lesson that has been taken back: closed", question.request_id)
    return kept


def take_answer(agent, event, sender, row, devanagari, started):
    """The reply if this message answers an open question; None if it is to be read as a new message."""
    hostel = event.group_hostel
    waiting = _in_force(agent, hostel, memory.open_questions(agent.conn, hostel, event.chat_id,
                                                             event.received_at))  # fmt: skip
    pointed = [q for q in waiting if event.reply_to is not None and event.reply_to in q.data["ids"]]
    if event.reply_to is not None and not pointed:
        return None  # said to some other message: never taken as the answer to a question
    # a forwarded message's "yes" is only ever one that points at it
    opens = [q for q in waiting if q in pointed or q.data["asked"] not in policy.NEEDS_POINTING]

    def is_guest(name):
        return bool(tools.find_booking(agent.conn, hostel, name=name))

    actor = actor_for(agent.conn, sender)

    def ignore():
        core.log.info("[u%s] an answer from someone who may not answer: ignored", event.update_id)
        return agent._close(db.log_request(agent.conn, **row), core.Reply("ignore"), started)

    def ask_which():
        """SPEC section 8: never choose between two open questions."""
        language = "deva" if devanagari else opens[-1].data["language"]
        request_id = db.log_request(agent.conn, **row | {"language": language})
        core.log.info("[u%s] could answer more than one open question: asking which", event.update_id)
        reply = core.Reply("ask", text=say(language, "ask.which_open"), asked="which_request")
        return agent._close(request_id, reply, started)

    if not pointed and not _one_message(opens) and memory.is_yes(event.text):
        return ask_which() if policy.belongs(actor, hostel) else ignore()
    found = [(q, reading) for q in pointed or opens
             if (reading := memory.read(q.data, event.text, is_guest))]  # fmt: skip
    if not found:
        return None
    theirs = [(q, reading) for q, reading in found
              if policy.may_answer(actor, hostel, asker=q.data["by"], bare=reading.bare,
                                   pointed=bool(pointed),
                                   only_asker=q.data["asked"] == "add_difference")]  # fmt: skip
    if not theirs:
        # A colleague's bare number is read as a new message; an outsider's answer is dropped.
        return None if policy.belongs(actor, hostel) else ignore()
    if len(theirs) > 1:
        if not _one_message([q for q, _ in theirs]):
            return ask_which()
        meanings = {(q.data["asked"], reading.kind, json.dumps(reading.updates, sort_keys=True))
                    for q, reading in theirs}  # fmt: skip
        if len(meanings) > 1:
            return _one_at_a_time(agent, event, row, devanagari, [q for q, _ in theirs], started)
    if any(reading.needs_model for _, reading in theirs):
        return ToCheck(tuple(theirs))
    return carry_on(agent, event, sender, row, devanagari, theirs, started)


def _one_message(questions) -> bool:
    """Whether these questions all came out of one staff message: the model split it into several requests."""
    return len({q.data["ids"][0] for q in questions}) <= 1


def _one_at_a_time(agent, event, row, devanagari, questions, started):
    """Two different questions on one message, both fitting: Reply cannot tell them apart. Neither is guessed;
    both are closed so that nothing is left waiting, and each is asked to be sent on its own."""
    for question in questions:
        memory.close(agent.conn, question.request_id, "ambiguous")
    language = "deva" if devanagari else questions[-1].data["language"]
    request_id = db.log_request(agent.conn, **row | {"language": language})
    core.log.info("[u%s] fits two parts of one message differently: asked to send them one at a time",
                  event.update_id)  # fmt: skip
    reply = core.Reply("ask", text=say(language, "ask.separately"), asked="unclear")
    return agent._close(request_id, reply, started)


@dataclass(frozen=True)
class ToCheck:
    """An answer in free text: taken only if the model, asked as usual, does not call the message chat."""

    pairs: tuple  # of (question, reading)


def is_not_chat(found: dict) -> bool:
    """The model sees a request in it, and not one that has to be handled as itself."""
    intents = {r["intent"] for r in found["requests"]}
    return bool(found["is_request"] and intents) and not intents & {
        "not_a_request", "safety_event", "complaint", "negative_feedback"}  # fmt: skip


def _drop_or_wait(agent, event, row, devanagari, question, kind, started):
    request_id = db.log_request(agent.conn, **row | {"parent_id": question.request_id})
    if kind == "wait":
        core.log.info("[u%s] asked to wait: req #%s stays open", event.update_id, question.request_id)
        return agent._close(request_id, core.Reply("ignore"), started)
    memory.close(agent.conn, question.request_id, "dropped")
    core.log.info("[u%s] drops req #%s: nothing was changed for it", event.update_id, question.request_id)
    language = "deva" if devanagari else question.data["language"]
    return agent._close(request_id, core.Reply("act", "T0", say(language, "dropped")), started)


def carry_on(agent, event, sender, row, devanagari, pairs, started):
    """The answer to one question, or to the several that one message was waiting on."""
    parts = [_carry_one(agent, event, sender, row, devanagari, question, reading, started, position)
             for position, (question, reading) in enumerate(pairs)]  # fmt: skip
    return core.combine(parts, once_each=True) if len(parts) > 1 else parts[0]


def _carry_one(agent, event, sender, row, devanagari, question, reading, started, position):
    """Add what the answer gives to the request and run it again, for whoever answered."""
    if reading.kind != "answer":
        return _drop_or_wait(agent, event, row, devanagari, question, reading.kind, started)
    if question.data["asked"] == "forward_yes":
        return _run_forwarded(agent, event, sender, row, devanagari, question, started)
    asked, model = question.data, question.data["wanted"]
    memory.close(agent.conn, question.request_id, "answered")
    core.log.info("[u%s] answers req #%s: %s", event.update_id, question.request_id,
                  logs.safe(reading.updates))  # fmt: skip
    # The model's "ask" has now been answered; any other caution of its still stands.
    wanted = model | {"entities": model["entities"] | reading.updates, "asked": None,
                      "action": "act" if model["action"] == "ask" else model["action"]}  # fmt: skip
    text = f"{asked['text']} / {event.text}"  # the checks on wording see the question and the answer
    if "lookup" in agent.on:
        wanted = signed(wanted, text)
    language = "deva" if devanagari else asked["language"]
    row = row | {"raw_text": text, "language": language, "parent_id": question.request_id,
                 "turns": asked["turns"] + 1}  # fmt: skip
    return serve(agent, replace(event, text=text), sender, row, language, wanted, started, position,
                 earlier=question)  # fmt: skip


# --- when a button's change cannot be confirmed ----------------------------------------------------------


def report_unconfirmed(agent, request, kind, booking, now: datetime) -> tuple[str, int]:
    """(what the staff thread is told, the ID of the card that gives it to a person)."""
    line = say(request["language"] or "english", "unconfirmed", booking=booking)
    return _hand_over(agent, request, kind, booking, now, "unconfirmed", line)


def _hand_over(agent, request, kind, booking, now: datetime, why: str, line: str) -> tuple[str, int]:
    """A change a button asked for did not come off: `line` for the thread, and a card for a person."""
    asked = SimpleNamespace(received_at=now, text=request["raw_text"])
    card_id = agent._escalate(request["id"], asked, kind, {"booking_id": booking}, "P2",
                              snapshot=snapshot_of(why, None, None))  # fmt: skip
    db.update(agent.conn, "requests", request["id"], outcome="escalated", resolved_at=None)  # it waits again
    return "\n".join([line, say(request["language"] or "english", "escalated")]), card_id


def undo_by_button(agent, row, request, actor, now: datetime):
    """Carry out an undo the rules have already allowed: (the reply, the ID of a card or None)."""
    language = request["language"] or "english"
    call = tools.Call(f"button-undo-{row['id']}", actor.staff_id, now.isoformat(), auto=True)
    try:
        agent._write(request["id"], row["hostel_id"], "undo_last_action", action_id=row["id"], call=call)
    except core._Unconfirmed as unseen:
        line, card_id = report_unconfirmed(agent, request, "undo", unseen.booking, now)
        return core.Reply("escalate", "T1", line, priority="P2"), card_id
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        line = say(language, "failed", why=replies.why(language, code))
        if "faults" in agent.on and isinstance(error, core.SYSTEM_FAULTS):
            line, card_id = _hand_over(agent, request, "undo", row["booking_id"], now, "write_failed", line)
            return core.Reply("escalate", "T1", line, priority="P2"), card_id
        return core.Reply("act", "T1", line), None
    line = say(language, "done.undo_last_action", booking=row["booking_id"])
    return core.Reply("act", "T1", line, claims_done=True), None


def _tap_undo(agent, event):
    """An Undo press that reaches the agent as an event: the latest change in this hostel still in effect."""
    found = agent.conn.execute(
        "SELECT a.id FROM actions a JOIN bookings b ON b.id = a.booking_id WHERE b.hostel_id = ? "
        "AND a.tool != 'undo_last_action' AND a.undone_at IS NULL ORDER BY a.id DESC LIMIT 1",
        (event.group_hostel,)).fetchone()  # fmt: skip
    row = buttons.undo_row(agent.conn, found["id"]) if found else None
    request = buttons.undo_request(agent.conn, row) if row else None
    if request is None:
        return core.Reply("ignore")
    actor = actor_for(agent.conn, event.sender)
    verdict = buttons.undo_verdict(row, actor, event.received_at)
    if verdict.action != "act":
        key = buttons.UNDO_REFUSALS.get(verdict.reason, "tap.undo_not_yours")
        return core.Reply("refuse", text=say(request["language"] or "english", key))
    reply, _ = undo_by_button(agent, row, request, actor, event.received_at)
    return reply


# --- Approve and Reject ------------------------------------------------------------------------------------


def latest_card(conn, hostel) -> int | None:
    row = conn.execute(
        "SELECT a.id FROM approvals a JOIN requests r ON r.id = a.request_id WHERE r.hostel_id = ? "
        "ORDER BY a.id DESC LIMIT 1", (hostel,)).fetchone()  # fmt: skip
    return row["id"] if row else None


def decide_card(agent, card_id, staff_id, verb, now: datetime, reason: str = ""):
    """(the reply for the staff thread, the ID of a fresh card or None). `verb` is "approve" or "reject".

    Only a pending card is decided, only by an approver, and a change runs only if what it depends on is
    still as it was when the card was posted.
    """
    card = db.decode(agent.conn.execute("SELECT * FROM approvals WHERE id = ?", (card_id,)).fetchone())
    request = db.get_request(agent.conn, card["request_id"])
    language, hostel = request["language"] or "english", request["hostel_id"]
    actor = actor_for(agent.conn, staff_id)
    if not policy.may_decide_card(actor):
        db.log_tool_call(agent.conn, request["id"], "approval_denied", {"by": staff_id, "wanted": verb})
        return core.Reply("refuse", card["tier"], say(language, "tap.only_approver")), None
    if card["state"] != "pending":
        return core.Reply("ignore", card["tier"]), None

    def decided(state):
        db.update(agent.conn, "approvals", card_id, state=state, decided_by=actor.staff_id,
                  decided_at=now.isoformat(), reason=reason or None)  # fmt: skip
        if state != "stale":  # a stale card is replaced: the request still waits
            db.update(agent.conn, "requests", request["id"], resolved_at=now.isoformat())
        core.log.info("card #%s %s by %s", card_id, state, actor.staff_id)

    if verb == "reject":
        decided("rejected")
        line = say(language, "card.rejected")
        if reason:
            line += "\n" + say(language, "card.because", reason=reason)
        return core.Reply("refuse", card["tier"], line), None
    if not policy.approval_executes(card["tool"], card["tier"]):
        decided("approved")
        return core.Reply("escalate", card["tier"], say(language, "card.approved_central")), None

    intent, entities = request["intent"], (card["args"] or {}) | {"confidence": 1.0}
    requester = actor_for(agent.conn, request["staff_id"])
    try:
        view = _look(agent, request["id"], intent, entities, requester, hostel, request["raw_text"], now)
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        return core.Reply("confirm", card["tier"],
                          say(language, "unchecked", why=replies.why(language, code))), None  # fmt: skip
    again = policy.decide(intent, entities, requester, view)
    # Still a change an approver may carry out: one that waits for them, or one now allowed even without them
    # (the day's cap has reset since the card was posted).
    still = (again.action == "confirm" or again.reason in EXECUTABLE_ESCALATIONS
             or (again.action, again.tier) == ("act", "T1"))  # fmt: skip
    then = card["snapshot"]["state"]
    if not still or json.loads(json.dumps(facts.state(view))) != then:
        decided("stale")
        planned = plan(intent, entities, view, again) if still else None
        fresh = db.insert(
            agent.conn, "approvals", request_id=request["id"], priority=card["priority"],
            created_at=now.isoformat(), args=card["args"], summary=card["summary"],
            tool=planned["tool"] if planned else None, tier=card["tier"] if planned else None,
            snapshot=snapshot_of("changed" if still else again.reason, planned, view),
            deadline=policy.deadline(card["priority"], now).isoformat())  # fmt: skip
        return core.Reply("confirm", card["tier"], say(language, "card.stale"),
                          priority=card["priority"]), fresh  # fmt: skip

    planned = card["snapshot"]["plan"]
    call = tools.Call(f"card-{card_id}", actor.staff_id, now.isoformat(), auto=False)
    decided("approved")
    try:
        made = run_plan(agent, request["id"], hostel, planned, call)
    except core._Unconfirmed as unseen:
        line, new_card = report_unconfirmed(agent, request, intent, unseen.booking, now)
        return core.Reply("escalate", card["tier"], line, priority="P2"), new_card
    except tools.ToolError as error:
        code = getattr(error, "code", type(error).__name__)
        line, new_card = say(language, "failed", why=replies.why(language, code)), None
        if "faults" in agent.on and isinstance(error, core.SYSTEM_FAULTS):
            booking = planned["args"].get("booking_id")
            line, new_card = _hand_over(agent, request, intent, booking, now, "write_failed", line)
        return core.Reply("escalate", card["tier"], line), new_card
    line, cause, done = done_line(language, made)
    return core.Reply("act", card["tier"], line, cause=cause, claims_done=done), None


def tap(agent, event):
    """A button tap that reaches the agent as an event: Approve and Reject mean the latest card of this
    hostel, Undo the latest change."""
    if event.kind == "tap_undo":
        return _tap_undo(agent, event)
    verb = {"tap_approve": "approve", "tap_reject": "reject"}.get(event.kind)
    card_id = latest_card(agent.conn, event.group_hostel)
    if verb is None or card_id is None:
        return core.Reply("ignore")
    reply, _ = decide_card(agent, card_id, event.sender, verb, event.received_at, event.text)
    return reply
