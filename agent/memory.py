"""Conversation memory (D36): what was asked, and whether a later message answers it.

Only reading happens here. A question is kept on its request's row. What an answer leads to is decided by the
same rules as any request (agent/gate.py); who may answer is in agent/policy.py.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime

from agent import db, policy

# The words an answer may be made of, each with the dev or regression case it was taken from (D23: a test
# checks it, and none comes from a held-out message).
ANSWER_WORDS = {
    "yes": {"haan": "D9", "हाँ": "D8"},
    "no": {"nahi": "D-R8", "नहीं": "B5"},
    "undo": {"undo": "D6"},
    "insist": {"total": "D9", "lagana": "D9"},
    "cancel": {"cancel": "D7"},
    "wait": {"ek min": "D2"},
    # A whole phrase that says what is wrong. Its words are never accepted one by one: "nahi" alone is a no.
    "problem": {"nahi khul raha": "F2", "khul nahi raha": "G8"},
    # Filler says nothing about what a number is, so it may stand beside any answer.
    "filler": {
        "that": "D7", "request": "D7", "karo": "A11", "ka": "C11", "sorry": "A10", "hai": "G10b",
        "hi": "G10b", "sahi": "G10b", "bhai": "D9", "kar": "G1a", "do": "G1a",
    },
    # These make a number point at something ("105 wala", "105 pe"), so never beside an amount.
    "pointing": {"wala": "C-O1", "वाले": "H8a", "pe": "D3a", "पर": "B10", "se": "A10", "ko": "A10"},
    # These say what a number is. Each question lets only its own pass: "room 105" is never an amount.
    "room": {"room": "D-O1", "कमरा": "A8"},
    "bed": {"bed": "A10", "बेड": "A8"},
    "locker": {"locker": "A3", "लॉकर": "C9"},
    "number": {"number": "H8b", "नंबर": "B10"},
    "whose": {"booking": "A2", "guest": "A1"},
}  # fmt: skip
EVERY_THING = ("pointing", "room", "bed", "locker", "number", "whose")
THINGS_IN_AN_ANSWER = {
    "booking": ("pointing", "room", "locker", "number", "whose"),
    "to_bed": ("pointing", "bed", "number"), "from_bed": ("pointing", "bed", "number"),
    "bed_unavailable": ("pointing", "bed", "number"), "locker": ("pointing", "locker", "number"),
    "reason": ("pointing",),
    "which_request": ("pointing", "room", "bed", "locker", "number", "whose"),
    "unclear": EVERY_THING,  # the answer is an action: it may say what the action is on
}  # fmt: skip
# Questions that a plain "no" ends.
YES_OR_NO = ("confirm_repeat", "confirm_amount", "confirm_linked", "add_difference", "forward_yes")
BOOKING_ID = re.compile(r"gs\d{5}")
CURRENCY = {"rs", "rupees", "रुपये"}  # what may stand beside a number that is still "bare"
NUMBER_FOR = {"to_bed": "to_bed", "bed_unavailable": "to_bed", "from_bed": "from_bed", "locker": "locker",
              "amount": "amount"}  # fmt: skip
LONGEST_REASON = 3  # words, besides filler
CHOICES_FROM, CHOICES_UP_TO = 2, 4  # fewer or more than this are not listed
ASKED_AGAIN = 1  # how often the same question is repeated before a person takes it


@dataclass(frozen=True)
class Question:
    request_id: int
    data: dict


@dataclass(frozen=True)
class Reading:
    kind: str  # "answer" (`updates` are the details it gives), "drop" or "wait"
    updates: dict = field(default_factory=dict)
    bare: bool = False  # nothing but a number (D36)
    needs_model: bool = False  # free text: the model must not call it chat


# --- what was asked --------------------------------------------------------------------------------------


def remember(conn, request_id: int, data: dict) -> None:
    db.update(conn, "requests", request_id, pending=data | {"state": "open"})


def close(conn, request_id: int, state: str) -> None:
    row = conn.execute("SELECT pending FROM requests WHERE id = ?", (request_id,)).fetchone()
    db.update(conn, "requests", request_id, pending=json.loads(row["pending"]) | {"state": state})


def open_questions(conn, hostel: str, chat_id, now: datetime) -> list[Question]:
    """This chat's questions still waiting for an answer, oldest first. Old ones are no longer open."""
    rows = conn.execute(
        "SELECT id, pending FROM requests WHERE pending IS NOT NULL AND hostel_id = ? AND chat_id IS ? "
        "AND json_extract(pending, '$.state') = 'open' ORDER BY id", (hostel, chat_id))  # fmt: skip
    found = [Question(row["id"], json.loads(row["pending"])) for row in rows]
    return [q for q in found if
            (now - datetime.fromisoformat(q.data["at"])).total_seconds() <= policy.QUESTION_MINUTES * 60]


def sent(conn, request_id: int, message_id: int) -> None:
    """The agent's message that carried the question: a Telegram Reply to it points at this question."""
    row = conn.execute("SELECT pending FROM requests WHERE id = ?", (request_id,)).fetchone()
    data = json.loads(row["pending"])
    db.update(conn, "requests", request_id, pending=data | {"ids": [*data["ids"], message_id]})


def supersede(conn, hostel: str, chat_id, sender, intent: str, message_id, now: datetime) -> None:
    """A later request of a kind closes the same person's open question about it: it must not act later.
    Another part of the same message is not a later request."""
    for question in open_questions(conn, hostel, chat_id, now):
        same = question.data["by"] == sender and question.data["intent"] == intent
        if same and question.data["ids"][0] != message_id:
            close(conn, question.request_id, "superseded")


def withdraw(conn, hostel: str, chat_id, message_id: int, now: datetime) -> None:
    """The message was edited: every question that came out of it closes, however many answers later. Left
    open, one "haan" would carry out the old version as well as the new."""
    rows = conn.execute(
        "WITH RECURSIVE mine(id) AS (SELECT id FROM requests WHERE message_id = ? AND hostel_id IS ? "
        "AND chat_id IS ? UNION SELECT c.id FROM requests c JOIN mine ON c.parent_id = mine.id) "
        "SELECT id FROM mine", (message_id, hostel, chat_id))  # fmt: skip
    theirs = {row["id"] for row in rows}
    for question in open_questions(conn, hostel, chat_id, now):
        if question.request_id in theirs:
            close(conn, question.request_id, "superseded")


# --- reading an answer -----------------------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    """Letters, combining marks and digits, so Devanagari words stay whole."""
    said = policy.said_plainly(text)
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in said).split()


def _known(kind: str) -> set[str]:
    return {policy.said_plainly(word) for word in ANSWER_WORDS.get(kind, {})}


def _booking(said: list[str], rest: list[str], is_guest) -> dict | None:
    """A booking ID, a room number or a guest's name, and nothing else. An ID wins over a room."""
    ids = [word for word in said if BOOKING_ID.fullmatch(word)]
    by_locker = any(word in _known("locker") for word in said)
    if by_locker and any(word in _known("room") for word in said):
        return None
    numbers = [word for word in rest if word.isdecimal()]
    other = [word for word in rest if not word.isdecimal() and not BOOKING_ID.fullmatch(word)]
    if len(ids) == 1 and len(numbers) <= 1 and not other:
        return {"booking_id": ids[0].upper(), "room": None, "guest_name": None}
    if ids:
        return None
    if len(numbers) == 1 and not other and len(numbers[0]) <= 9:
        found = {"booking_id": None, "room": None, "guest_name": None}
        return found | ({"locker": int(numbers[0])} if by_locker else {"room": numbers[0]})
    if other and not numbers and is_guest(" ".join(other)):
        return {"guest_name": " ".join(other), "booking_id": None, "room": None}
    return None


def is_yes(text: str) -> bool:
    return _only(words_of(text), "yes")


def is_plain_undo(text: str) -> bool:
    """"undo" and nothing but filler beside it."""
    return _only(words_of(text), "undo")


def _chosen(question: dict, said: list[str], rest: list[str], bare: bool) -> dict | None:
    """What a listed choice sets, if the message is its number or a detail that fits exactly one."""
    choices = question.get("choices") or []
    if not choices or not choices[0]["numbered"]:
        return None  # in a list of beds a number is the bed's own number, never its place in the list
    if bare and len(rest) == 1 and rest[0].isdecimal() and 1 <= int(rest[0]) <= len(choices):
        return choices[int(rest[0]) - 1]["set"]
    if question["asked"] != "which_request" or not rest:
        return None
    fits = [choice for choice in choices if set(rest) <= set(choice["words"])]
    return fits[0]["set"] if len(fits) == 1 else None


def _one_number(rest: list[str]) -> int | None:
    """The number, if one number is all that is left."""
    return int(rest[0]) if len(rest) == 1 and rest[0].isdecimal() and len(rest[0]) <= 9 else None


def _only(said: list[str], kind: str) -> bool:
    """Words of this kind and filler, with at least one of the kind."""
    wanted = _known(kind)
    return any(w in wanted for w in said) and all(w in wanted or w in _known("filler") for w in said)


def _amount_check(question: dict, rest: list[str]) -> "Reading | None":
    """"Confirm this unusual amount": yes, or the same number. Another number replaces the amount."""
    numbers = [w for w in rest if w.isdecimal()]
    others = [w for w in rest if not w.isdecimal()]
    if len(numbers) > 1 or any(w not in _known("yes") for w in others) or not (numbers or others):
        return None
    if numbers and int(numbers[0]) != question["entities"].get("amount"):
        return Reading("answer", {"amount": int(numbers[0]), "amount_confirmed": False})
    return Reading("answer", {"amount_confirmed": True})


def _insists(question: dict, said: list[str]) -> "Reading | None":
    """After an edit raised a charge: a yes, or the new total said as the total, and nothing else (D30)."""
    passing = _known("filler") | _known("yes") | _known("insist") | CURRENCY
    rest = [w for w in said if w not in passing]
    total = str(question["total"])
    if rest not in ([], [total]):
        return None
    agrees = any(w in _known("yes") for w in said) or (rest == [total] and "total" in said)
    return Reading("answer", {}) if agrees else None


def _states_the_action(question: dict, text: str) -> bool:
    """"What should I do with it?" is answered by a message that says what to do, and says nothing else."""
    intent = question["intent"]
    if not policy.says_what_to_do(intent, text):
        return False
    left = " ".join(words_of(text))
    for phrase in _known("problem"):
        left = left.replace(phrase, " ")
    for word in policy.ACTION_WORDS.get(intent, {}):
        stem = policy.word_pattern(word)  # a Devanagari stem takes its ending with it
        left = re.sub(stem if word.isascii() else stem + r"[\u0900-\u097f]*", " ", left)
    about = {str(v).casefold() for v in question["entities"].values() if isinstance(v, (str, int))}
    passing = about.union(*(_known(kind) for kind in ("filler", *EVERY_THING)))
    return all(w in passing for w in words_of(left))


def read(question: dict, text: str, is_guest) -> Reading | None:
    """`text` as an answer to `question`, or None. The whole message has to be the asked detail and filler:
    anything left over means it is not an answer. `is_guest(name)` says if this hostel has such a guest."""
    said = words_of(text)
    if not said:
        return None
    asked = question["asked"]
    if " ".join(w for w in said if w not in _known("filler")) in _known("wait"):
        return Reading("wait")
    if _only(said, "cancel"):  # "cancel that request", never "cancel GS11303": that names something else
        return Reading("drop")
    if asked in YES_OR_NO and _only(said, "no"):
        return Reading("drop")
    if asked == "add_difference":
        return _insists(question, said)
    if asked == "forward_yes":
        return Reading("answer", {}) if _only(said, "yes") else None
    if asked == "confirm_linked":  # money on a booking nobody named: a yes counts as a bare number does
        return Reading("answer", {}, bare=True) if _only(said, "yes") else None
    bare = any(w.isdecimal() for w in said) and all(w.isdecimal() or w in CURRENCY for w in said)
    passing = _known("filler").union(*(_known(kind) for kind in THINGS_IN_AN_ANSWER.get(asked, ())))
    rest = [w for w in said if w not in CURRENCY and (bare or w not in passing)]
    updates = _chosen(question, said, rest, bare)
    if updates is not None:
        return Reading("answer", updates, bare)
    if asked == "booking":
        updates = _booking(said, rest, is_guest)
    elif asked in NUMBER_FOR and (number := _one_number(rest)) is not None:
        updates = {NUMBER_FOR[asked]: number}
    elif asked == "confirm_amount" and (found := _amount_check(question, rest)):
        return Reading(found.kind, found.updates, bare)
    elif asked == "confirm_repeat" and _only(said, "yes"):
        updates = {"repeat_confirmed": True}
    elif asked == "unclear" and _states_the_action(question, text):
        updates = {}
    elif asked == "reason" and not bare:
        # No digits at all: "GS11204" or "bed7" is about something else.
        plain = not any(any(ch.isdigit() for ch in w) or w in _known("yes") | _known("no") for w in rest)
        if plain and 0 < len(rest) <= LONGEST_REASON:
            return Reading("answer", {"reason": " ".join(rest)}, needs_model=True)
    if updates is None:
        return None
    # On a booking taken from an earlier message, a yes to any other money question is just as guarded.
    return Reading("answer", updates, bare or (bool(question.get("linked")) and _only(said, "yes")))
