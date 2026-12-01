"""Readable reports: the plain-words review table (D22), a run's failures by error label, and the
side-by-side summary of all runs."""

import argparse
import json
from collections import Counter
from pathlib import Path

from agent import tools
from eval import compare, run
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
    "silent_noop": "{tool} says it worked but changes nothing",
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
    if turn.get("reply"):
        timing.append("replies to the question with Telegram's Reply")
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


# --- failures by error label, and the summary of all runs ------------------------------------------

# SPEC section 13. A person's label (runs/<id>/labels.json) always replaces the suggestion made here.
LABELS = {
    "U1": "misread intent or Hinglish", "U2": "should have asked, did not",
    "U3": "asked when it should not have",
    "E1": "wrong entity or wrong change", "P1": "policy miss", "T1": "tool or mock bug",
    "G1": "gate error: missed request or false trigger", "R1": "bad or unsafe reply", "X1": "product issue",
}  # fmt: skip


def suggest_label(result: dict) -> str:
    invariants = result["invariants"]
    if invariants["policy_violation"] or invariants["safety_missed"] or invariants["double_applied"]:
        return "P1"
    expected, actual = result["expected"], result["actual"]
    if actual != expected and "ignore" in (expected, actual):
        return "G1"
    if expected == "ask" and actual in ("act", "confirm"):
        return "U2"
    if actual == "ask" and expected != "ask":
        return "U3"
    if not result["db_ok"]:
        return "E1"
    if invariants["done_without_readback"] or not result["cause_ok"]:
        return "R1"
    return "U1"


def _rows(directory):
    return [json.loads(line) for line in (Path(directory) / "results.jsonl").read_text().splitlines()]


def failures(directory, cases: dict) -> str:
    """Every failing case of a run (first repeat in which it failed), grouped by error label."""
    directory = Path(directory)
    chosen = directory / "labels.json"
    by_hand = json.loads(chosen.read_text()) if chosen.exists() else {}
    unknown = sorted(set(by_hand.values()) - set(LABELS))
    if unknown:
        raise ValueError(f"labels.json uses {', '.join(unknown)}, which is not in the taxonomy")
    rows, failed = _rows(directory), {}
    for row in rows:
        if not row["result"]["passed"]:
            failed.setdefault(row["id"], row)
    played = Counter(row["id"] for row in rows)
    times_failed = Counter(row["id"] for row in rows if not row["result"]["passed"])
    groups = {}
    for case_id, row in failed.items():
        label = by_hand.get(case_id) or suggest_label(row["result"])
        groups.setdefault(label, []).append((case_id, row, case_id not in by_hand))
    total = len({row["id"] for row in rows})
    out = [f"# Failures: {directory.name}", "", f"{len(failed)} of {total} cases failed.",
           "Labels marked (suggested) are guesses by rule, to be confirmed in triage."]  # fmt: skip
    for label in sorted(groups):
        out += ["", f"## {label}: {LABELS[label]} ({len(groups[label])})"]
        for case_id, row, suggested in sorted(groups[label], key=lambda item: item[0]):
            result = row["result"]
            expected_db = cases.get(case_id, {}).get("expect", {}).get("final_db")
            out += ["", f"### {case_id}" + (" (suggested)" if suggested else "")]
            out += [f"- message: {e['turn']['text'] or '[' + e['turn'].get('kind', 'text') + ']'}"
                    for e in row["exchanges"]]  # fmt: skip
            if played[case_id] > 1:  # some cases fail only now and then
                out.append(f"- failed in {times_failed[case_id]} of {played[case_id]} repeats")
            out.append(f"- expected: {result['expected']}; got: {result['actual']}")
            if not result["db_ok"]:
                out.append(f"- expected changes: {expected_db}; actual changes: {row['record']['changes']}")
            if result["must_not_called"]:
                out.append(f"- called but must not: {', '.join(result['must_not_called'])}")
            if not result["cause_ok"]:
                out.append("- did not name the expected cause")
            if result["questions"] < result["min_questions"]:
                out.append("- did not ask the question it had to")
            out += [f"- {name.replace('_', ' ')}: {why}"
                    for name, found in result["invariants"].items() for why in found]  # fmt: skip
    return "\n".join(out) + "\n"


def summary(runs_directory) -> str:
    """One table with every run's metrics side by side."""
    metas = {d.name: json.loads((d / "meta.json").read_text())
             for d in sorted(Path(runs_directory).iterdir()) if (d / "meta.json").exists()}  # fmt: skip
    names = list(metas)
    metrics = dict.fromkeys(name for meta in metas.values() for name in meta["summary"]["mean"])
    out = ["# Runs side by side", "", "Means over repeats. n/a: nothing to measure.", "",
           "| Metric | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]  # fmt: skip
    for metric in metrics:
        values = [compare.shown(meta["summary"]["mean"].get(metric)) for meta in metas.values()]
        out.append(f"| {metric} | " + " | ".join(values) + " |")
    out.append("| tokens | " + " | ".join(str(meta["tokens"]["total"]) for meta in metas.values()) + " |")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Readable reports over the eval cases and runs.")
    commands = parser.add_subparsers(dest="what", required=True)
    commands.add_parser("review").add_argument("categories", nargs="+", help="for example G H I")
    commands.add_parser("run", help="write failures.md for a run folder and refresh SUMMARY.md").add_argument(
        "directory", type=Path)  # fmt: skip
    args = parser.parse_args()
    cases = run.load_cases(run.CASES_DIR / "dev.jsonl")
    if args.what == "review":
        print(review_table([case for case in cases if case["category"] in args.categories]), end="")
        return
    (args.directory / "failures.md").write_text(failures(args.directory, {c["id"]: c for c in cases}))
    (args.directory.parent / "SUMMARY.md").write_text(summary(args.directory.parent))
    print(f"wrote {args.directory}/failures.md and {args.directory.parent}/SUMMARY.md")


if __name__ == "__main__":
    main()
