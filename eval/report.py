"""Readable reports. So far: the plain-words table the owner reviews dev cases from (D22)."""

import argparse
import json

from agent import tools
from eval import run
from mock import seed

OUTCOMES = {
    "ignore": "No reply",
    "ask": "Asks a question",
    "act": "Acts or answers on its own",
    "confirm": "Posts a card for an approver to confirm",
    "escalate": "Sends it to a human in the ops group",
    "refuse": "Declines and says why",
}
TAPS = {"tap_approve": "taps Approve", "tap_reject": "taps Reject", "tap_undo": "taps Undo",
        "tap_down": "taps thumbs-down"}  # fmt: skip
NOT_TEXT = {"voice": "[voice note]", "photo": "[photo]", "sticker": "[sticker]"}
AI_FAULTS = {"garbled": "the AI answers nonsense", "down": "the AI is down"}
TOOL_FAULTS = {
    "timeout": "{tool} gets no answer (times out)",
    "error_500": "{tool} returns an error",
    "partial": "{tool} fails halfway",
    "stale_read": "{tool} returns out-of-date data",
    "bad_schema": "{tool} sends back an unreadable answer",
    "timeout_after_apply": "{tool} does the work but the answer is lost",
    "checkout_first": "the guest checks out just before {tool} runs",
}
SENT_AS = {"forward": "(forwards a message) ", "edit": "(edits the earlier message to) "}


def _people():
    staff = json.loads(seed.STAFF_FILE.read_text())["staff"]
    return {p["id"]: f"{p['name']} ({p['role']}, {p['hostel']})" for p in staff}


def _later(minutes):
    return f"{minutes // 60} h later" if minutes >= 60 and minutes % 60 == 0 else f"{minutes} min later"


def _change(change):
    if change.get("reverse_last_agent_action"):
        return "the central team reverses the agent's last change"
    return "someone else changes " + "; ".join(_records(change))


def _records(data):
    """final_db / outside-change sections, in words."""
    for section, records in data.items():
        for key, value in records.items():
            if section == "charges":
                if value:
                    yield f"adds {' and '.join(f'Rs {amount}' for amount in value)} to {key}"
            elif section == "beds":
                yield f"{key} ends on bed {', '.join(value)}"
            else:
                label = {"lockers": "locker", "bookings": "booking", "guests": "guest of"}[section]
                yield f"{label} {key}: " + ", ".join(f"{k} {v}" for k, v in value.items())


def _turn(turn, case, people):
    sender = case["actor"]["id"] if turn["from"] == "staff" else turn["from"]
    who = people.get(sender, {"unknown": "Unknown person", "bot": "Another bot"}.get(sender, sender))
    kind = turn.get("kind", "text")
    timing = []
    if turn.get("after_minutes"):
        timing.append(_later(turn["after_minutes"]))
    if turn.get("delayed_minutes"):
        timing.append(f"delivered {turn['delayed_minutes']} min late")
    if turn.get("chat", "group") != "group":
        timing.append({"dm": "direct message", "unlisted": "unlisted chat"}.get(
            turn["chat"], f"in {turn['chat']}'s group"))  # fmt: skip
    if turn.get("duplicate"):
        timing.append("same update delivered again")
    prefix = f"({'; '.join(timing)}) " if timing else ""
    if kind == "outside_change":
        return f"{prefix}*Meanwhile, {_change(turn['change'])}*"
    if kind in TAPS:
        reason = f": “{turn['text']}”" if turn["text"] else ""
        return f"{prefix}**{who}** {TAPS[kind]}{reason}"
    marker = NOT_TEXT.get(kind, SENT_AS.get(kind, ""))
    return f"{prefix}**{who}**: {marker}{turn['text']}"


def _chat(case, people):
    lines = [_turn(turn, case, people) for turn in case["turns"]]
    for fault in case["faults"]:
        wording = AI_FAULTS if fault["tool"] == "llm" else TOOL_FAULTS
        what = wording[fault["kind"]].format(tool=fault["tool"])
        times = f" ({fault['times']} times)" if fault.get("times", 1) > 1 else ""
        lines.append(f"*Setup: {what}{times}*")
    for question, reply in case["sim_replies"].items():
        text = reply if isinstance(reply, str) else reply["text"]
        lines.append(f"*If asked for {question}: “{text}”*")
    return lines


def _expected(case):
    expect = case["expect"]
    labels = [label for label in (expect["tier"], expect.get("priority")) if label]
    lines = [f"**{OUTCOMES[expect['decision']]}**" + (f" [{', '.join(labels)}]" if labels else "")]
    changes = list(_records(expect["final_db"]))
    lines.append("; ".join(changes) if changes else "Nothing changes")
    if expect.get("cause"):
        lines.append(f"Must name the cause: {expect['cause']}")
    if expect.get("min_questions"):
        lines.append(f"Must ask at least {expect['min_questions']} question first")
    forbidden = set(expect["must_not"])
    if forbidden >= set(tools.WRITES):
        lines.append("Must not call any tool that changes data")
    elif forbidden:
        allowed = sorted(set(tools.WRITES) - forbidden)
        if 0 < len(allowed) <= 2:
            lines.append(f"Only {' and '.join(allowed)} may change data")
        else:
            lines.append("Must not call: " + ", ".join(sorted(forbidden)))
    if case.get("note"):
        lines.append(f"*Why: {case['note']}*")
    return lines


def _cell(lines):
    return "<br>".join(line.replace("|", "\\|").replace("\n", " ") for line in lines)


def review_table(cases: list[dict]) -> str:
    people = _people()
    out = [
        "# Dev cases for review",
        "",
        "**Do not read this until your held-out file is frozen (send me its code first).**",
        "",
        "Reply with only the IDs you disagree with, and why. T1 = automatic, T2 = approver confirms,",
        "T3 = human only. P0-P3 = how urgent an escalation is. H1 = Hostel A.",
    ]
    for category in sorted({case["category"] for case in cases}):
        rows = [case for case in cases if case["category"] == category]
        out += ["", f"## Category {category} ({len(rows)} cases)", "",
                "| ID | What happens in the chat | What should happen |", "|---|---|---|"]  # fmt: skip
        for case in rows:
            name = case["id"] + (" (hard)" if case.get("hard") else "")
            out.append(f"| {name} | {_cell(_chat(case, people))} | {_cell(_expected(case))} |")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Readable reports over the eval cases.")
    parser.add_argument("what", choices=["review"])
    parser.add_argument("categories", nargs="+", help="category letters, for example G H I")
    args = parser.parse_args()
    cases = run.load_cases(run.CASES_DIR / "dev.jsonl")
    print(review_table([case for case in cases if case["category"] in args.categories]), end="")


if __name__ == "__main__":
    main()
