"""Lessons [design: feedback loop, part 3]. One kind: at this hostel, a name staff use means a room.

A person corrects a request, code drafts the lesson from checked fields, a person approves it, and it can be
taken back. The line the model is given is built here from the name and the room number alone: nothing else
typed in a chat reaches it. Lessons live in a database of their own, so they outlive the bot's mock world.

python -m agent.lessons correct REQUEST --room-name NAME --room NUMBER --by STAFF
python -m agent.lessons list | label REQUEST --label U1 --by STAFF
python -m agent.lessons approve N --by STAFF [--live] | reject N --by STAFF | rollback N --by STAFF
"""

import argparse
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from agent import core, db, followups, gate, memory, policy, signals

ROOT = Path(__file__).resolve().parent.parent
LIVE_LOG = ROOT / "gostops-live.db"
STORE = ROOT / "gostops-lessons.db"
# Every word the agent already reads for itself: none of them can be taken as the name of a room.
RESERVED = frozenset(
    word
    for phrase in [
        *(w for words in policy.ACTION_WORDS.values() for w in words),
        *policy.NOT_TO_BE_DONE,
        *(p for phrases in policy.LINK_PHRASES.values() for p in phrases),
        *(w for words in memory.ANSWER_WORDS.values() for w in words),
    ]
    for word in policy.plain_words(phrase)
)
MOVES = {"approve": ("proposed", "approved"), "reject": ("proposed", "rejected"),
         "rollback": ("approved", "rolled_back")}  # fmt: skip


class Refused(Exception):
    """Why a correction, a label or a decision is not allowed."""


@dataclass(frozen=True)
class Lesson:
    id: int
    hostel: str
    room_name: str
    room: str
    status: str
    source_log: str
    source_request: int
    proposed_by: str
    created_at: str
    decided_by: str | None = None
    decided_at: str | None = None


def as_approved(number: int, hostel: str, written: dict) -> Lesson:
    """An approved lesson as an eval case writes it: its room name and room."""
    return Lesson(number, hostel, written["room_name"], written["room"], "approved", "case", 0, "case", "")


def line(lesson: Lesson) -> str:
    """The one sentence the model is given."""
    return core.lesson_line(lesson)


def open_store(path) -> "db.sqlite3.Connection":
    store = db.connect(path)
    store.executescript(db.LESSONS_SCHEMA)
    return store


def _read(rows) -> list[Lesson]:
    return [Lesson(**{f.name: row[f.name] for f in fields(Lesson)}) for row in rows]


def listed(store) -> list[Lesson]:
    return _read(store.execute("SELECT * FROM lessons ORDER BY id"))


def approved(store, hostel: str) -> list[Lesson]:
    """The only lessons the agent may use."""
    return _read(store.execute("SELECT * FROM lessons WHERE hostel = ? AND status = 'approved' ORDER BY id",
                               (hostel,)))  # fmt: skip


def _teacher(log, by: str, hostel: str) -> None:
    if not policy.may_teach(gate.actor_for(log, by), hostel):
        raise Refused(f"only an approver of {hostel} can do this, and {by} is not one")


def _request(log, log_name: str, row_id: int) -> signals.Request:
    signals.reconcile(log)  # so that an undo or a reversal done since is counted
    for found in signals.requests(log, log_name):
        if row_id in found.rows:
            if found.hostel is None:
                raise Refused(f"request {row_id} did not come from a hostel group")
            return found
    raise Refused(f"there is no request {row_id} in {log_name}")


def _check_label(label: str) -> None:
    if label not in policy.ERROR_LABELS:
        raise Refused(f"{label} is not an error label: {', '.join(sorted(policy.ERROR_LABELS))}")


def label(log, log_name: str, request_id: int, label: str, by: str) -> None:
    """A person's label for a mistake of any kind."""
    _check_label(label)
    found = _request(log, log_name, request_id)
    _teacher(log, by, found.hostel)
    db.update(log, "requests", found.id, error_label=label)


@contextmanager
def _writing(store):
    """Nobody else can write to the store between what is read here and what is saved."""
    store.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        store.execute("ROLLBACK")
        raise
    store.execute("COMMIT")


def correct(store, log, log_name: str, request_id: int, room_name: str, room: str, by: str, now: datetime,
            label: str = "U3") -> Lesson:  # fmt: skip
    """Draft a lesson from what a person says was meant. Nothing is used until it is approved."""
    _check_label(label)
    found = _request(log, log_name, request_id)
    _teacher(log, by, found.hostel)
    if not policy.may_be_corrected(found.outcome, found.feedback, found.flags, found.override):
        raise Refused("nothing says this request went wrong: it needs a thumbs-down, an undo, a reversal, "
                      "or to have ended in a question or with a person")  # fmt: skip
    if not log.execute("SELECT 1 FROM rooms WHERE hostel_id = ? AND number = ?",
                       (found.hostel, str(room))).fetchone():  # fmt: skip
        raise Refused(f"{found.hostel} has no room {room}")
    if problem := policy.room_name_problem(room_name, RESERVED):
        raise Refused(problem)
    name = " ".join(policy.plain_words(room_name))
    texts = [log.execute("SELECT raw_text FROM requests WHERE id = ?", (row,)).fetchone()[0]
             for row in found.rows]  # fmt: skip
    if not any(policy.names_in(text, name) for text in texts):
        raise Refused(f'"{name}" is not in that message')
    if followups.names_a_guest(log, found.hostel, name):
        raise Refused(f'"{name}" has a guest\'s name in it')
    with _writing(store):
        open_one = ("SELECT 1 FROM lessons WHERE hostel = ? AND room_name = ? "
                    "AND status IN ('proposed', 'approved')")  # fmt: skip
        if store.execute(open_one, (found.hostel, name)).fetchone():
            raise Refused(f'{found.hostel} already has a lesson for "{name}": roll back or reject it first')
        db.update(log, "requests", found.id, error_label=label)
        number = db.insert(store, "lessons", hostel=found.hostel, room_name=name, room=str(room),
                           status="proposed", source_log=db.run_of(log) or log_name, source_request=found.id,
                           proposed_by=by, created_at=now.isoformat())  # fmt: skip
    return next(lesson for lesson in listed(store) if lesson.id == number)


def decide(store, log, lesson_id: int, verb: str, by: str, now: datetime, check=None) -> Lesson:
    """Approve or reject a proposed lesson, or roll back an approved one. An approval counts only after the
    cases have been replayed with the lesson in place (eval/loop.py; `check` stands in for it in tests)."""
    lesson = next((x for x in listed(store) if x.id == lesson_id), None)
    if lesson is None:
        raise Refused(f"there is no lesson {lesson_id}")
    _teacher(log, by, lesson.hostel)
    wanted, becomes = MOVES[verb]
    if lesson.status != wanted:
        raise Refused(f"lesson {lesson_id} is {lesson.status}: only a {wanted} one can be {becomes}")
    others = approved(store, lesson.hostel)
    if verb == "approve":
        if check is None:
            from eval import loop  # only here: the running agent never needs the eval harness

            check = loop.check_lesson
        found = check(lesson, others)
        if not found.ok:
            raise Refused(f"lesson {lesson_id} is not approved.\n{found.report()}")
    with _writing(store):  # the check can take minutes: what it was run on may no longer hold
        status = next(x.status for x in listed(store) if x.id == lesson_id)
        if status != wanted:
            raise Refused(f"lesson {lesson_id} is now {status}: someone else decided it meanwhile")
        if verb == "approve" and approved(store, lesson.hostel) != others:
            raise Refused("the approved lessons changed while the cases were replayed, so what was checked "
                          "is out of date: run approve again")  # fmt: skip
        db.update(store, "lessons", lesson_id, status=becomes, decided_by=by, decided_at=now.isoformat())
    return next(x for x in listed(store) if x.id == lesson_id)


# --- the commands ----------------------------------------------------------------------------------------


def _gate(live: bool):
    """The check an approval runs, as the command runs it: it prints what it found."""
    from eval import loop, run  # only here: the running agent never needs the eval harness

    if live:
        load_dotenv(ROOT / ".env")
    model = core.groq_llm(os.environ) if live else None

    def check(lesson, others):
        print("replaying the dev and regression cases with the lesson in place ...", flush=True)
        try:
            found = loop.check_lesson(lesson, others, live=model)
        except run.LiveRunFailed as error:
            raise Refused(f"the live check could not finish, so nothing was approved. {error}") from None
        if found.ok:
            print(found.report())
        return found

    return check


def describe(lesson: Lesson) -> str:
    return (f"lesson {lesson.id} [{lesson.status}] {lesson.hostel}: {line(lesson)[2:]} "
            f"(from {lesson.source_log}#{lesson.source_request}, by {lesson.proposed_by})")  # fmt: skip


def _arguments(argv):
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--log", type=Path, default=LIVE_LOG, help="the request log to read")
    shared.add_argument("--store", type=Path, default=STORE, help="where lessons are kept")
    parser = argparse.ArgumentParser(prog="python -m agent.lessons", description="Teach the agent, by hand.")
    commands = parser.add_subparsers(dest="what", required=True)
    commands.add_parser("list", parents=[shared])
    for what in ("correct", "label", *MOVES):
        one = commands.add_parser(what, parents=[shared])
        one.add_argument("number", type=int, help="a request number, or a lesson number to decide")
        one.add_argument("--by", required=True, help="your staff ID: an approver's")
        if what == "approve":
            saved = "ask the real model for any answer the check has none saved for"
            one.add_argument("--live", action="store_true", help=saved)
        if what == "correct":
            one.add_argument("--room-name", required=True)
            one.add_argument("--room", required=True)
            one.add_argument("--label", default="U3")
        if what == "label":
            one.add_argument("--label", required=True)
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _arguments(argv)
    if args.what == "list":
        found = listed(open_store(args.store))
        print("\n".join(map(describe, found)) or "no lessons")
        return
    if not args.log.is_file():
        sys.exit(f"no log at {args.log}")
    log, now = db.connect(args.log), datetime.now(policy.IST)
    try:
        if args.what == "label":
            label(log, args.log.name, args.number, args.label, args.by)
            print(f"request {args.number} labelled {args.label}")
            return
        store = open_store(args.store)
        if args.what == "correct":
            lesson = correct(store, log, args.log.name, args.number, args.room_name, args.room, args.by, now,
                             args.label)  # fmt: skip
        else:
            check = _gate(args.live) if args.what == "approve" else None
            lesson = decide(store, log, args.number, args.what, args.by, now, check)
        print(describe(lesson))
    except (Refused, core.ConfigError) as why:
        sys.exit(str(why))


if __name__ == "__main__":
    main()
