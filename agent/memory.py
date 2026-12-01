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
    "filler": {
        "room": "D-O1", "कमरा": "A8", "wala": "C-O1", "वाले": "H8a", "bed": "A10", "बेड": "A8", "pe": "D3a",
        "पर": "B10", "se": "A10", "ka": "C11", "ko": "A10", "sorry": "A10", "hai": "G10b", "hi": "G10b",
        "sahi": "G10b", "bhai": "D9", "kar": "G1a", "do": "G1a", "number": "H8b", "नंबर": "B10",
        "booking": "A2", "guest": "A1", "locker": "A3", "लॉकर": "C9",
    },
}  # fmt: skip
BOOKING_ID = re.compile(r"gs\d{5}")
CURRENCY = {"rs", "rupees", "रुपये"}  # what may stand beside a number that is still "bare"


@dataclass(frozen=True)
class Question:
    request_id: int
    data: dict


@dataclass(frozen=True)
class Reading:
    kind: str  # "answer": `updates` are the details it gives
    updates: dict = field(default_factory=dict)
    bare: bool = False  # nothing but a number (D36)
    needs_model: bool = False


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


def supersede(conn, hostel: str, chat_id, sender, intent: str, now: datetime) -> None:
    """A new request of a kind closes the same person's open question about it: it must not act later."""
    for question in open_questions(conn, hostel, chat_id, now):
        if question.data["by"] == sender and question.data["intent"] == intent:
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
    numbers = [word for word in rest if word.isdecimal()]
    other = [word for word in rest if not word.isdecimal() and not BOOKING_ID.fullmatch(word)]
    if len(ids) == 1 and len(numbers) <= 1 and not other:
        return {"booking_id": ids[0].upper(), "room": None, "guest_name": None}
    if ids:
        return None
    if len(numbers) == 1 and not other:
        return {"room": numbers[0], "booking_id": None, "guest_name": None}
    if other and not numbers and is_guest(" ".join(other)):
        return {"guest_name": " ".join(other), "booking_id": None, "room": None}
    return None


def read(question: dict, text: str, is_guest) -> Reading | None:
    """`text` as an answer to `question`, or None. The whole message has to be the asked detail and filler:
    anything left over means it is not an answer. `is_guest(name)` says if this hostel has such a guest."""
    said = words_of(text)
    if not said:
        return None
    rest = [word for word in said if word not in _known("filler")]
    bare = any(w.isdecimal() for w in said) and all(w.isdecimal() or w in CURRENCY for w in said)
    if bare:
        rest = [word for word in said if word not in CURRENCY]
    if question["asked"] == "booking":
        updates = _booking(said, rest, is_guest)
        return None if updates is None else Reading("answer", updates, bare)
    return None
