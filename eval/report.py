"""Readable reports: the plain-words review table (D22), a run's failures by error label, and the
side-by-side summary of all runs."""

import argparse
import json
import statistics
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from agent import db, lessons, policy, signals, tools
from eval import compare, run, score
from mock import seed

ROOT = Path(__file__).resolve().parent.parent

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


# --- the weekly report over the live log [design: feedback loop, part 4] -----------------------------------

WEEK = timedelta(days=7)
REOPENED_WITHIN = timedelta(hours=24)
FIX_TIME = timedelta(days=14)  # a failure this long after a lesson was approved: the lesson did not fix it
DAY_HOURS = range(7, 23)  # 07:00 to 23:00 in the hostel
NO_RATE = "No wrong-action rate: the live log has no answer key. 👎, undo and override are the signals."
REOPENED_MEANS = (
    "Reopened: the same booking and kind of request within 24 h of a resolved one. It is a sign, "
    "not proof: two separate charges on one booking in a day count too."
)


@contextmanager
def _opened(logs):
    """[(file name, connection)] for the logs. A log named twice is read once."""
    found = [(path.name, db.connect(path)) for path in dict.fromkeys(Path(p).resolve() for p in logs)]
    try:
        yield found
    finally:
        for _, conn in found:
            conn.close()


class Card(NamedTuple):
    request: object  # signals.Request
    id: int
    state: str
    deadline: datetime


def _read(opened) -> tuple[list, list]:
    """Every request and every card in the opened logs. Each log is reconciled first."""
    requests, cards = [], []
    for name, conn in opened:
        signals.reconcile(conn)
        found = signals.requests(conn, name)
        requests += found
        by_row = {number: request for request in found for number in request.rows}
        for card in conn.execute("SELECT id, request_id, state, deadline FROM approvals ORDER BY id"):
            if card["request_id"] in by_row:
                deadline = datetime.fromisoformat(card["deadline"])
                cards.append(Card(by_row[card["request_id"]], card["id"], card["state"], deadline))
    return requests, cards


def _overdue(cards, now) -> list:
    return [card for card in cards if card.state == "pending" and card.deadline < now]


def _name(request) -> str:
    return f"{request.log}#{request.id}"


def _reopened(requests) -> set:
    """The resolved requests that came back: the same booking and kind of request within a day."""
    found, in_order = set(), sorted(requests, key=lambda r: r.ts)
    for position, first in enumerate(in_order):
        if first.outcome != "resolved" or not first.booking_id:
            continue
        until = (first.resolved_at or first.ts) + REOPENED_WITHIN
        if any(later.booking_id == first.booking_id and later.intent == first.intent
               and first.ts < later.ts <= until for later in in_order[position + 1 :]):  # fmt: skip
            found.add(_name(first))
    return found


def _minutes_to_resolution(requests, daytime: bool) -> str:
    # a card a person decided is finished too, though its request stays marked as escalated
    taken = [(r.resolved_at - r.ts).total_seconds() / 60 for r in requests
             if r.outcome in ("resolved", "escalated") and r.resolved_at
             and (r.ts.astimezone(policy.IST).hour in DAY_HOURS) is daytime]  # fmt: skip
    if not taken:
        return "n/a"
    middle = statistics.median(taken)
    return "under 0.1" if middle < 0.1 else f"{round(middle, 1):g}"


def _week(requests, cards, reopened, now) -> dict:
    """The counts for one week's requests. With no request at all there is nothing to count."""
    with_card = {_name(card.request) for card in cards}
    ours = {_name(r) for r in requests}

    def number(test):
        return str(sum(1 for r in requests if test(r)))

    counted = {
        "Requests": number(lambda r: True),
        "Resolved without a person": number(lambda r: r.outcome == "resolved" and _name(r) not in with_card),
        "Asked": number(lambda r: r.outcome == "asked"),
        "Escalated": number(lambda r: r.outcome == "escalated"),
        "Refused": number(lambda r: r.outcome == "refused"),
        "Failed": number(lambda r: r.outcome == "failed"),
        "👎": number(lambda r: r.feedback == "down"),
        "Undone": number(lambda r: "undone" in r.flags),
        "Overridden": number(lambda r: r.override is not None),
        "Reopened": number(lambda r: _name(r) in reopened),
        "Cards past their deadline, still waiting": str(
            sum(_name(card.request) in ours for card in _overdue(cards, now))),
    }  # fmt: skip
    if not requests:
        counted = dict.fromkeys(counted, "n/a")
    return counted | {
        "Median minutes to resolution, day": _minutes_to_resolution(requests, True),
        "Median minutes to resolution, night": _minutes_to_resolution(requests, False),
    }


def _fix_status(members, taught) -> str:
    """What has been done about a group of failures: a lesson made from one of them."""
    sources = {(request.source, number) for request in members for number in request.rows}
    ours = [lesson for lesson in taught if (lesson.source_log, lesson.source_request) in sources]
    if approved := [lesson for lesson in ours if lesson.status == "approved"]:
        since = min(datetime.fromisoformat(lesson.decided_at) for lesson in approved) + FIX_TIME
        return "fix did not work" if any(r.ts >= since for r in members) else "lesson approved"
    return "lesson proposed" if any(lesson.status == "proposed" for lesson in ours) else "none"


def _failure_table(requests, reopened, taught, week_start) -> list[str]:
    groups = {}
    for r in requests:
        if (r.feedback == "down" or "undone" in r.flags or r.override or r.label or r.outcome == "failed"
                or _name(r) in reopened):  # fmt: skip
            key = (r.intent or "unknown", r.label or "unlabelled", r.tool or "no tool")
            groups.setdefault(key, []).append(r)
    if not groups:
        return ["none"]
    lines = ["| Request type | Error label | Tool | This week | All | Requests | Fix |", "|---" * 7 + "|"]
    for key, members in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
        recent = sum(r.ts >= week_start for r in members)
        cells = [*key, str(recent), str(len(members)), ", ".join(map(_name, members)),
                 _fix_status(members, taught)]  # fmt: skip
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "A failure nobody has labelled is grouped apart from the labelled ones: label it with "
                  "`python -m agent.lessons label`."]  # fmt: skip
    return lines


def _unseen(taught, given: set) -> list[str]:
    """Lessons that are a fix, or waiting to be, but come from a log this report was not given. Without a word
    about them, "none" in the Fix column reads as nothing having been tried."""
    missing = [lesson for lesson in taught
               if lesson.status in ("proposed", "approved") and lesson.source_log not in given]  # fmt: skip
    if not missing:
        return []
    said = ("The Fix column cannot count these, each made from a log not given here (name the earlier "
            "logs in logs/history/ after --log):")  # fmt: skip
    return ["", said, *(f"- {lessons.describe(lesson)}" for lesson in missing)]


def weekly(logs, store, now: datetime) -> str:
    """One page on the week up to `now`. `store` is where lessons are kept; a report never creates it."""
    with _opened(logs) as opened:
        requests, cards = _read(opened)
        given = {db.run_of(conn) or name for name, conn in opened}
    requests = [r for r in requests if r.ts < now and r.outcome != "ignored"]
    taught = lessons.listed(lessons.open_store(store)) if store and Path(store).is_file() else []
    week_start = now - WEEK
    reopened = _reopened(requests)
    this_week = [r for r in requests if r.ts >= week_start]
    last_week = [r for r in requests if week_start - WEEK <= r.ts < week_start]
    this, last = (_week(chosen, cards, reopened, now) for chosen in (this_week, last_week))
    when = [moment.astimezone(policy.IST).strftime("%d %b %H:%M") for moment in (week_start, now)]
    out = [f"# Weekly report, {when[0]} to {when[1]} (IST)", "",
           "Logs: " + ", ".join(dict.fromkeys(Path(p).name for p in logs)), "",
           "| | This week | Last week |", "|---|---|---|"]  # fmt: skip
    out += [f"| {name} | {value} | {last[name]} |" for name, value in this.items()]
    overdue = dict.fromkeys(_name(card.request) for card in _overdue(cards, now))
    out += ["", f"Waiting past the deadline now, however old: {', '.join(overdue) or 'none'}", "", NO_RATE]
    out += ["", REOPENED_MEANS]
    out += ["", "## Failures", "", *_failure_table(requests, reopened, taught, week_start)]
    out += _unseen(taught, given)
    waiting = [lesson for lesson in taught if lesson.status == "proposed"]
    decided = [lesson for lesson in taught if lesson.status in ("approved", "rolled_back")
               and week_start <= datetime.fromisoformat(lesson.decided_at) < now]  # fmt: skip
    for title, chosen in (("Lessons waiting for approval", waiting),
                          ("Approved or rolled back this week", decided)):  # fmt: skip
        out += ["", f"## {title}", ""]
        out += [f"- {lessons.describe(lesson)}" for lesson in chosen] or ["none"]
    return "\n".join(out) + "\n"


# --- alerts [design: feedback loop, part 4] ----------------------------------------------------------------

GONE_WRONG_ABOVE = 10  # more than 1 change in 10 with a 👎, an undo or an override
# What the log says when a tool itself broke. Anything else it logs as an error is a tool saying no, such as
# "the payment failed" or "that bed is taken": a normal answer.
TOOL_FAULTS_LOGGED = frozenset({"ToolTimeout", "ToolServerError", "PartialFailure", "SchemaError",
                                "UnknownTool", "BadArguments"})  # fmt: skip
TOOL_FAILING_ABOVE = 10  # more than 1 call in 10 ...
TOOL_CALLS_AT_LEAST = 5  # ... once there are this many to judge by


@dataclass(frozen=True)
class Alert:
    key: str  # the same for the same problem, so that it is sent once
    text: str


def _policy_alerts(name, conn) -> list[Alert]:
    """Every change in the log that the scorer's own policy check (written apart from the gate) rejects. Each
    is named after the change that made it true, so a second one of the same kind is news again."""
    actions = [db.decode(row) for row in conn.execute("SELECT * FROM actions ORDER BY id")]
    facts, found, before = score.facts_of(conn), [], Counter()
    for upto, action in enumerate(actions, start=1):
        now = Counter(score.policy_violations({"expect": {}}, {"actions": actions[:upto]}, facts))
        found += [Alert(f"policy:{name}:{action['id']}:{why}",
                        f"Policy violation in {name}, change {action['id']}: {why}")
                  for why in now - before]  # fmt: skip
        before = now
    return found


def alerts_of(opened, now: datetime) -> list[Alert]:
    """What a developer should look at now, over [(name, connection)] logs."""
    requests, cards = _read(opened)
    found = [alert for name, conn in opened for alert in _policy_alerts(name, conn)]
    since, week = now - WEEK, "{}-W{:02}".format(*now.isocalendar()[:2])
    changes = [r for r in requests if r.tool and since <= r.ts < now]
    wrong = [r for r in changes if r.feedback == "down" or "undone" in r.flags or r.override]
    if len(wrong) * GONE_WRONG_ABOVE > len(changes):
        said = f"{len(wrong)} of {len(changes)} changes in the last 7 days drew a 👎, an undo or an override"
        found.append(Alert(f"signals:{week}", f"{said}: {', '.join(map(_name, wrong))}"))
    found += [Alert(f"card:{card.request.log}:{card.id}",
                    f"Card {card.id} ({_name(card.request)}) is past its deadline and still waiting")
              for card in _overdue(cards, now)]  # fmt: skip
    calls, failed = Counter(), Counter()
    for _, conn in opened:
        for call in conn.execute("SELECT name, error, verified, ts FROM tool_calls ORDER BY id"):
            if since <= datetime.fromisoformat(call["ts"]) < now:
                calls[call["name"]] += 1
                failed[call["name"]] += call["error"] in TOOL_FAULTS_LOGGED or call["verified"] == 0
    found += [Alert(f"tool:{tool}:{week}",
                    f"{tool} failed {failed[tool]} of {total} calls in the last 7 days")
              for tool, total in sorted(calls.items())
              if total >= TOOL_CALLS_AT_LEAST and failed[tool] * TOOL_FAILING_ABOVE > total]  # fmt: skip
    return found


def alerts(logs, now: datetime) -> list[Alert]:
    with _opened(logs) as opened:
        return alerts_of(opened, now)


def _live_command(args) -> None:
    if missing := [str(path) for path in args.log if not path.is_file()]:
        sys.exit(f"no log at {', '.join(missing)}")
    if args.what == "alerts":
        found = alerts(args.log, args.now or datetime.now(policy.IST))
        print("\n".join(alert.text for alert in found) or "no alerts")
        return
    page = weekly(args.log, args.store, args.now or datetime.now(policy.IST))
    if args.out is None:
        print(page, end="")
        return
    args.out.write_text(page)
    print(f"wrote {args.out}")


def main():
    parser = argparse.ArgumentParser(description="Readable reports over the eval cases and runs.")
    commands = parser.add_subparsers(dest="what", required=True)
    commands.add_parser("review").add_argument("categories", nargs="+", help="for example G H I")
    commands.add_parser("run", help="write failures.md for a run folder and refresh SUMMARY.md").add_argument(
        "directory", type=Path)  # fmt: skip
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--log", type=Path, nargs="+", required=True, help="one or more request logs")
    shared.add_argument("--now", type=datetime.fromisoformat, help="look at the week up to this time")
    page = commands.add_parser("weekly", parents=[shared], help="one page on the last week of the live log")
    page.add_argument("--store", type=Path, default=lessons.STORE, help="where lessons are kept")
    page.add_argument("--out", type=Path, help="write the page here")
    commands.add_parser("alerts", parents=[shared], help="what a developer should look at now")
    args = parser.parse_args()
    if args.what in ("weekly", "alerts"):
        return _live_command(args)
    cases = run.load_cases(run.CASES_DIR / "dev.jsonl")
    if args.what == "review":
        print(review_table([case for case in cases if case["category"] in args.categories]), end="")
        return
    (args.directory / "failures.md").write_text(failures(args.directory, {c["id"]: c for c in cases}))
    (args.directory.parent / "SUMMARY.md").write_text(summary(args.directory.parent))
    print(f"wrote {args.directory}/failures.md and {args.directory.parent}/SUMMARY.md")


if __name__ == "__main__":
    main()
