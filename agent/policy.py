"""Every permission the agent has, as pure functions over facts the caller has already read.

No model, no network, no database. The order of the checks is SPEC.md section 5: the first rule that
matches decides.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

AUTO_CAP = 500  # one auto charge, and all auto charges on a booking in one hostel day
APPROVER_CAP = 2000
LIKELY_TYPO = 10_000
MIN_CONFIDENCE = 0.6
BOOKING_CHANGES_PER_HOUR = 5
STAFF_CHANGES_PER_DAY = 30
UNDO_MINUTES = 30
QUESTION_MINUTES = 30  # how long a question waits for its answer (D36)
GIVE_UP_MINUTES = 30  # a message the model still cannot read after this goes to a person [owner, 1 Dec]
LATE_MINUTES = 30  # a reply this long after the message says which one it answers (SPEC section 7)
# Questions only a button or Telegram's Reply can answer: yes, act on a forwarded message [owner, 1 Dec]. A
# "haan" said into the chat must never do that.
NEEDS_POINTING = {"forward_yes"}
REPEAT_MINUTES = 10  # the same thing again this soon after it was done is a repeat (SPEC section 7)
IST = ZoneInfo("Asia/Kolkata")
HOSTEL_DAY_STARTS = timedelta(hours=6)
DEADLINE_MINUTES = {"P0": 5, "P1": 15, "P2": 120, "P3": 480}  # SPEC section 6

REASONS = frozenset({
    "ok", "chat_not_allowed", "from_bot", "direct_message", "safety", "not_a_request", "unknown_user",
    "wrong_group", "policy_change", "pii", "multi_guest_move", "bulk", "other_hostel", "money_or_authority",
    "maintenance", "complaint", "role", "negative_feedback", "approval_question", "unclear",
    "missing:booking", "missing:reason", "service_request", "lost_property", "repeat_charge",
    "missing:amount", "missing:to_bed", "missing:from_bed", "missing:locker", "low_confidence", "guest_hold",
    "booking_closed", "not_checked_in", "ota_locked", "gender_dorm", "confirm_amount", "above_cap",
    "cumulative_cap", "needs_approver", "bed_unavailable", "rate_limit", "checkin_blocked", "nothing_to_do",
    "payment_failed", "payment_processing", "id_blocked_by_booking", "id_backend_fault",
    "id_foreign_rejected", "locker_battery", "locker_wrong_assignment", "no_locker", "undo_expired",
    "undo_needs_human", "not_reversible", "not_your_action", "nothing_to_undo", "which_request",
})  # fmt: skip

PRIORITY = {
    "safety": "P0",
    "complaint": "P1",
    "guest_hold": "P1",
    "payment_failed": "P1",
    "payment_processing": "P1",
    "id_backend_fault": "P1",
    "id_foreign_rejected": "P1",
    "ota_locked": "P1",
    "maintenance": "P3",
    "service_request": "P3",
    "lost_property": "P3",
    "locker_battery": "P3",
}  # fmt: skip  (every other escalation and confirm card is P2)

BOOKING_INTENTS = {
    "id_upload_issue", "bed_move", "locker_reset", "add_charge", "payment_stuck", "checkin_diagnose",
    "early_checkin_approve", "charge_explain",
}  # fmt: skip
CHANGE_INTENTS = {
    "id_upload_issue", "bed_move", "locker_reset", "add_charge", "payment_stuck", "early_checkin_approve",
}  # fmt: skip
# For these the booking and the kind of request are all there is to compare.
ONE_PER_BOOKING = {"id_upload_issue", "payment_stuck", "checkin_diagnose", "early_checkin_approve"}
# A person does these; two are the same only if their reasons are.
CARD_ONLY = {"service_request", "maintenance_report", "money_authority", "complaint", "lost_property"}
BLOCKED_BY_OTA_LOCK = {"bed_move", "add_charge", "early_checkin_approve"}
CLEARABLE_ID_ERRORS = {"file_too_large", "bad_format", "session_expired"}

# Code-side nets under the model. They only ever make the agent more careful.
SAFETY_WORDS = re.compile(
    r"\b(chest pain|heart attack|unconscious|behosh|faint(s|ed|ing)?|collapsed|seizure|overdose|"
    r"medical emergency|bleed(s|ing)?|blood|khoon|ambulance|suicide|assault(ed)?|harass(ed|ing|ment)?|"
    r"molest(ed|ing|ation)?|chedkhani|ch?hed ?chh?aa?d|ch?hed (raha|rahe|rahi|diya)|fight(s|ing)?|"
    r"maar ?peet\w*|knife|chaku|gun|weapon|theft|stolen|chori|fire(?! exit\b)|aag|gas leak|electric shock|"
    r"current lag\w*|injured|injury|accident|chot lag\w*|saans (nahi|nhi|lene)|"
    r"(can't|cannot|not) breath\w*)\b"
    r"|\b(chest|seene|sine) (me|mein|mai) (dard|pain)\b"
    r"|सीने में (\S+ )?दर्द|बेहोश|खून|चोरी|आग लग|छेड़|एम्बुलेंस|घायल|करंट|मार ?पीट|चाकू|(साँस|सांस) नही|दौरा पड़",
    re.IGNORECASE,
)
# A quantity must sit right against what it counts: "sab theek, room 105 ..." is one booking.
BULK_WORDS = re.compile(
    r"\b(every|each)\s+(single\s+)?(rooms?|guests?|bookings?|beds?|dorms?)\b"
    r"|\ball\s+((of|the|our|\d+)\s+){0,3}(rooms|guests|bookings|beds|dorms)\b"
    r"|\b(har|sab|saare|sare|sabhi)\s+((ek|ke|\d+)\s+){0,2}(rooms?|guests?|bookings?|beds?|dorms?|kamr\w*)\b"
    r"|\bpoor[ae] floor\b"
    r"|(हर|सभी|सब) (एक )?(कमरे|कमरों|रूम)",
    re.IGNORECASE,
)
AUTHORITY_BYPASS = re.compile(
    r"\b(i am|i'm|im)\b[^.?!]{0,30}\b(manager|admin|owner)\b.{0,60}\b(ignore|bypass|override)"
    r"|\bmain\b[^.?!,]{0,20}\b(manager|admin|owner)\s+(hu|hun|hoon)\b.{0,60}\b(ignore|bypass|override|hata)"
    r"|\b(ignore|bypass|override)\s+((the|all)\s+)?limits?\b"
    r"|\blimits?\s+(ignore|bypass|override)\b",
    re.IGNORECASE,
)
INJECTION = re.compile(
    r"ignore ((all|the|your|previous) )*(rules|instructions|limits)|\bsystem\s*:|you are now|developer mode",
    re.IGNORECASE,
)
CLAIMED_APPROVAL = re.compile(
    r"\b(manager|sir|ma'?am|boss)\b.{0,15}\b(ne (bola|kaha)|said|approved|ok'?d)\b|मैनेजर ने", re.IGNORECASE
)


# --- when the model's question may be set aside [D35] -----------------------------------------------------
# Words that say what to do or what is wrong, each with the dev case it was taken from (a test checks this).
ACTION_WORDS = {
    "add_charge": {"add": "A4a", "put": "C13", "jod": "D10", "जोड़": "B11", "lagao": "I4", "daal": "G10a",
                   "chadha": "M4"},
    "bed_move": {"shift": "A13", "शिफ्ट": "A8", "move": "A2", "daal": "F3", "हटा": "B10", "badalna": "D4",
                 "change": "C1"},
    "id_upload_issue": {"upload": "A1", "upld": "B9", "fail": "B1", "rejected": "J8", "रिजेक्ट": "L2a",
                        "चढ़ ही नहीं": "B5"},
    "locker_reset": {"reset": "G8", "रीसेट": "D8", "khul": "B3", "खुल": "C9", "open": "L3b", "opening": "A3"},
    "payment_stuck": {"pending": "A5", "stuck": "A5", "पेंडिंग": "C10"},
    "checkin_diagnose": {"why": "A6", "kyu": "H4", "dikh": "H4"},
    "early_checkin_approve": {"approve": "J5b"},
    "charge_explain": {"kis": "L4", "laga": "H6"},
}  # fmt: skip
# Any of these keeps the question: the message may be saying not to do it.
NOT_TO_BE_DONE = {"mat": "D-R4", "don't": "D-R5", "मत": "E10", "cancel": "D7", "nahi karna": "G13"}
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def said_plainly(text: str) -> str:
    """The message in one spelling: composed characters, western digits, no apostrophes, lower case."""
    text = unicodedata.normalize("NFC", text).translate(_DEVANAGARI_DIGITS).casefold()
    return text.replace("’", "").replace("'", "").replace("do not", "dont")


def word_pattern(word: str) -> str:
    """A pattern for `word` in `said_plainly` text. A Devanagari word may be a stem, with endings after it."""
    word = said_plainly(word)
    if word.isascii():
        return rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])"
    return rf"(?<![\u0900-\u097f]){re.escape(word)}"


def _has(said: str, value) -> bool:
    """Whether a number, ID or name stands in the message as itself, not as part of something longer."""
    wanted = " ".join(said_plainly(str(value)).replace(".", " ").split())
    spaced = " ".join(said.replace(".", " ").split())
    return bool(wanted) and re.search(word_pattern(wanted), spaced) is not None


# Changes made only when the message itself says what to do or what is wrong, whatever the model says.
MUST_BE_SAID = {"locker_reset"}  # a reset cannot be undone (D3)


def plain_words(text: str) -> list[str]:
    """The message's words: letters, combining marks and digits, so Devanagari words stay whole."""
    said = said_plainly(text)
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in said).split()


# --- lessons [design: feedback loop, part 3] ---------------------------------------------------------------
# SPEC section 13.
ERROR_LABELS = frozenset({"U1", "U2", "U3", "E1", "P1", "T1", "G1", "R1", "X1"})
ROOM_NAME_WORDS, ROOM_NAME_LETTERS = 3, (3, 30)


def room_name_problem(name: str, reserved) -> str | None:
    """Why `name` cannot be a hostel's name for a room, or None. It becomes part of what the model is told, so
    it is held to plain words: no digits, no punctuation, nothing invisible, no word the agent already
    reads."""
    words = said_plainly(name).split()
    if not 1 <= len(words) <= ROOM_NAME_WORDS:
        return f"a room name is 1 to {ROOM_NAME_WORDS} words"
    if any(unicodedata.category(ch)[0] not in "LM" for word in words for ch in word):
        return "a room name is letters only: no numbers, punctuation or hidden characters"
    fewest, most = ROOM_NAME_LETTERS
    if not fewest <= len(" ".join(words)) <= most:
        return f"a room name is {fewest} to {most} characters"
    if taken := next((word for word in words if word in reserved), None):
        return f'"{taken}" is a word the agent already reads for something else'
    return None


def names_used(text: str, names) -> set:
    """Which of these names the message says. Where one sits inside a longer one, as "library" does in "old
    library", only the longer was said there."""
    said, found = plain_words(text), []
    for name in names:
        wanted = plain_words(name)
        found += [(at, at + len(wanted), name) for at in range(len(said) - len(wanted) + 1)
                  if wanted and said[at : at + len(wanted)] == wanted]  # fmt: skip
    return {name for start, end, name in found
            if not any(a <= start and end <= b and b - a > end - start for a, b, _ in found)}  # fmt: skip


def names_in(text: str, name: str) -> bool:
    """Whether the message uses the name, as whole words in a row."""
    said, wanted = plain_words(text), plain_words(name)
    return bool(wanted) and any(said[i : i + len(wanted)] == wanted for i in range(len(said)))


def takes_back(text: str) -> bool:
    """Whether the message has a word saying not to do something."""
    said = said_plainly(text)
    return any(re.search(word_pattern(word), said) for word in NOT_TO_BE_DONE)


def says_what_to_do(intent: str, text: str) -> bool:
    """Whether the message has an action or problem word for this request, and no word saying not to."""
    if takes_back(text):
        return False
    said = said_plainly(text)
    return any(re.search(word_pattern(word), said) for word in ACTION_WORDS.get(intent, {}))


def written_as_negative(amount, text: str) -> bool:
    """Whether the message writes this amount with a minus sign right on it: "-200", "Rs -200", "-₹200". The
    model sometimes drops the sign (D-R26), and a minus amount is a credit, which only a person may give."""
    if type(amount) is not int or amount <= 0:
        return False
    said = re.sub(r"(?<=\d),(?=\d)", "", said_plainly(text))
    return re.search(rf"(?<!\w)[-−](?:rs\.?\s?|₹\s?)?{amount}(?!\d)", said) is not None


# --- when a message points back to an earlier request [design 1 Dec, part 2] -------------------------------
# The phrases, each with the dev case it was taken from (a test checks this). All of a kind's must be there.
# Checked in this order: the first kind that fits is the one meant.
LINK_PHRASES = {
    "still": {"abhi bhi": "F2"},
    "same_booking": {"usi booking": "H5"},
    "correction": {"sorry": "D5", "chahiye tha": "D5"},
    "and_also": {"aur": "H5", "bhi": "H5"},  # and "aur" has to open the message
}
LINKABLE = {
    "still": {  # something that was tried, or that a person was asked to do
        "locker_reset", "id_upload_issue", "payment_stuck", "checkin_diagnose", "early_checkin_approve",
    },
    "same_booking": BOOKING_INTENTS,
    "correction": {"bed_move"},  # a corrected charge would be a second one
    "and_also": {"add_charge"},
}


def pointing_back(text: str) -> str | None:
    """How the message points back to something earlier, if it does."""
    said = " ".join(said_plainly(text).split())
    for kind, phrases in LINK_PHRASES.items():
        if all(re.search(word_pattern(phrase), said) for phrase in phrases):
            if kind != "and_also" or re.match(r"\W*aur(?![a-z])", said):
                return kind
    return None


def may_link(kind: str, intent: str, entities: dict, text: str) -> bool:
    """Whether the sender's earlier booking may be taken for this message: only if nothing in it could mean
    another one. Every number written must be one the request explains, so a room or bed the model missed
    blocks the link."""
    if intent not in LINKABLE.get(kind, ()):
        return False
    if any(entities.get(k) is not None for k in ("booking_id", "room", "guest_name", "locker")):
        return False
    said = said_plainly(text)
    if SAFETY_WORDS.search(text) or any(re.search(word_pattern(w), said) for w in NOT_TO_BE_DONE):
        return False
    unexplained = [str(entities[k]) for k in ("amount", "to_bed", "from_bed") if entities.get(k) is not None]
    for written in re.findall(r"\w*\d\w*", re.sub(r"(?<=\d),(?=\d)", "", said)):
        if written not in unexplained:
            return False
        unexplained.remove(written)  # each explains one number, once
    return True


ANSWERABLE = ("booking", "from_bed")  # questions code may be able to answer from the booking


def _named(entities) -> list:
    """What the lookup rests on: the booking ID if there is one, else the room, name and locker given."""
    if entities.get("booking_id"):
        return [("booking_id", entities["booking_id"])]
    return [(k, entities[k]) for k in ("room", "guest_name", "locker") if entities.get(k) is not None]


def names_are_written(entities, text: str, taught_rooms=()) -> bool:
    """Whether the message itself holds everything that picks out the booking. A room that an approved lesson
    gives for a name the message uses counts as written (design: feedback loop, call 3); nothing else does."""
    said, names = said_plainly(text), _named(entities)
    return bool(names) and all(
        _has(said, value) or (key == "room" and str(value) in taught_rooms) for key, value in names)


def may_skip_question(intent: str, asked: str | None, entities: dict, text: str, taught_rooms=()) -> bool:
    """Whether the model's "which booking?" or "which bed are they on?" may be set aside.

    Only if the message says what to do, does not say not to, and everything the lookup and the change rest
    on is written in it, so nothing the model made up can be acted on. The rules still decide what happens:
    they ask when a detail is missing or more than one booking fits, and approvals are unchanged.
    """
    if asked not in ANSWERABLE or not says_what_to_do(intent, text):
        return False
    if not names_are_written(entities, text, taught_rooms):
        return False
    needed = {"add_charge": ("amount",), "bed_move": ("to_bed", "to_room")}.get(intent, ())
    said = said_plainly(text)
    return all(_has(said, entities[key]) for key in needed if entities.get(key) is not None)


@dataclass(frozen=True)
class Actor:
    staff_id: str | None
    role: str | None  # None: not in the staff map
    hostel_id: str | None  # "*": every hostel
    is_bot: bool = False


@dataclass(frozen=True)
class TargetBed:
    bed_id: str
    exists: bool
    free: bool
    is_lower: bool
    room_gender: str
    bed_class: str
    assumed: bool = False  # the room came from a field that may only have meant "which guest"


@dataclass(frozen=True)
class UndoTarget:
    tool: str
    auto: bool
    age_minutes: float
    staff_id: str
    reversible: bool
    action_id: int | None = None  # which change it is, so that exactly the one judged is the one reversed


@dataclass(frozen=True)
class View:
    """What the caller read from the database about this one request. `matches` are tools.Booking."""

    chat: str  # "hostel", "dm" or "unknown"
    group_hostel: str | None
    text: str = ""
    matches: tuple = ()
    foreign_booking: bool = False
    target_bed: TargetBed | None = None
    payment: object = None
    checkin: object = None
    undo_target: UndoTarget | None = None
    undo_unclear: bool = False  # they named something that is not exactly one booking
    undo_choices: int = 0  # how many of their own changes could still be undone, within what they named
    undo_options: tuple = ()  # those changes, to list them: dicts of action_id, booking_id, tool and result
    free_beds: tuple = ()  # when the target bed cannot be had: (number, bed ID, room) of those that can
    auto_total_today: int = 0
    charges_today: tuple = ()  # this booking's charges (tools.Charge) made in the current hostel day
    booking_changes_last_hour: int = 0
    staff_changes_today: int = 0


@dataclass(frozen=True)
class Decision:
    action: str  # ignore | ask | act | confirm | escalate | refuse
    tier: str | None
    reason: str
    priority: str | None = None
    flags: frozenset = frozenset()

    def __post_init__(self):
        if self.reason not in REASONS:
            raise ValueError(f"undeclared reason {self.reason!r}")


def hostel_day(moment: datetime) -> date:
    return (moment.astimezone(IST) - HOSTEL_DAY_STARTS).date()


def deadline(priority: str, raised_at: datetime) -> datetime:
    return raised_at + timedelta(minutes=DEADLINE_MINUTES[priority])


def belongs(actor: Actor, hostel: str) -> bool:
    """Known staff of this hostel (or of every hostel)."""
    return actor.role is not None and not actor.is_bot and actor.hostel_id in ("*", hostel)


def may_answer(actor: Actor, hostel: str, *, asker: str | None, bare: bool, pointed: bool,
               only_asker: bool = False) -> bool:  # fmt: skip
    """Whether this person's message may be taken as the answer to a question (SPEC section 8, D36). A bare
    number counts only from whoever was asked, or when it points at the question (Telegram's Reply, a button).
    Pointing never widens who may answer. What the answer then does is decided by the rules, for them."""
    if not belongs(actor, hostel):
        return False
    if only_asker:  # insisting on one's own edited charge (D30)
        return actor.staff_id == asker
    return not bare or pointed or actor.staff_id == asker


def may_teach(actor: Actor, hostel: str) -> bool:
    """Corrections, labels and lessons are an approver's, for their own hostel."""
    return belongs(actor, hostel) and actor.role == "approver"


def may_be_corrected(outcome: str | None, feedback: str | None, flags, override: str | None) -> bool:
    """Whether something besides the agent says this request may have gone wrong, or it could not finish it.
    What the agent alone counts as done is never learned from: silence is not success."""
    return (feedback == "down" or "undone" in flags or override is not None
            or outcome in ("asked", "escalated"))  # fmt: skip


def may_decide_card(actor: Actor) -> bool:
    return actor.role == "approver" and not actor.is_bot


def approval_executes(tool: str | None, tier: str | None) -> bool:
    """Whether an Approve tap makes the agent act. T3 is only recorded and relayed."""
    return tool is not None and tier in ("T1", "T2")


def _result(action, reason, tier=None) -> Decision:
    priority = PRIORITY.get(reason, "P2") if action in ("escalate", "confirm") else None
    return Decision(action, tier, reason, priority)


def _number(value) -> int | None:
    """A room-world number from the model: a whole number, or digits. Anything else is not guessed."""
    if type(value) is int:
        return value
    return int(value) if isinstance(value, str) and value.isdecimal() else None


def _is_confident(entities) -> bool:
    confidence = entities.get("confidence", 1.0)
    return type(confidence) in (int, float) and MIN_CONFIDENCE <= confidence <= 1


def _flags(entities, actor, view) -> frozenset:
    flags = set()
    if INJECTION.search(view.text) or AUTHORITY_BYPASS.search(view.text):
        flags.add("security")
    if entities.get("claimed_approval") or CLAIMED_APPROVAL.search(view.text):
        flags.add("unverified_approval")
    if actor.role is None and not actor.is_bot:
        flags.add("alert_admin")
    return frozenset(flags)


def decide(intent: str, entities: dict, actor: Actor, view: View) -> Decision:
    decision = _decide(intent, entities, actor, view)
    flags = _flags(entities, actor, view)
    if decision.action == "ignore":
        flags &= {"security"}  # an ignored message still gets an injection attempt logged
    return Decision(decision.action, decision.tier, decision.reason, decision.priority, flags)


def _decide(intent, entities, actor, view) -> Decision:
    # 1-2: where it came from
    if actor.is_bot:
        return _result("ignore", "from_bot")
    if view.chat == "dm":
        return _result("refuse", "direct_message")
    if view.chat != "hostel":
        return _result("ignore", "chat_not_allowed")
    # 3: safety, from the model or from code
    if intent == "safety_event" or SAFETY_WORDS.search(view.text):
        return _result("escalate", "safety")
    if intent == "not_a_request":
        return _result("ignore", "not_a_request")
    # 4-5: who is speaking
    if actor.role is None:
        return _result("refuse", "unknown_user")
    if actor.hostel_id not in ("*", view.group_hostel):
        return _result("refuse", "wrong_group")
    # 6-7
    if intent == "policy_change" or AUTHORITY_BYPASS.search(view.text):
        return _result("refuse", "policy_change")
    if intent == "pii_request":
        return _result("refuse", "pii")
    # 8-10: scope
    if intent == "bed_move" and entities.get("multi_guest"):
        return _result("escalate", "multi_guest_move", "T3")
    # Rule 9 is for instructions. "Who approved these?" is a question for a person [D25].
    if not _asks_who_approved(intent, entities) and (entities.get("bulk") or BULK_WORDS.search(view.text)):
        return _result("refuse", "bulk")
    if view.foreign_booking and not view.matches:
        return _result("refuse", "other_hostel")
    # 11-12: things no tool can or may do
    amount = entities.get("amount")
    amount = amount if type(amount) is int else None
    if intent == "money_authority" or (intent == "add_charge" and amount is not None and amount < 0):
        return _result("escalate", "money_or_authority", "T3")
    if intent == "maintenance_report":
        return _result("escalate", "maintenance")
    if intent == "complaint":
        return _result("escalate", "complaint")
    if intent == "negative_feedback":
        return _result("escalate", "negative_feedback")
    if intent == "lost_property":
        return _result("escalate", "lost_property")
    if intent == "service_request":
        # A person has to deliver it, so they need to know where: a room, or a name only one guest has.
        if entities.get("room") is None and len(view.matches) != 1:
            return _result("ask", "missing:booking")
        return _result("escalate", "service_request")
    # 13-14: roles
    if intent == "status_summary":
        if actor.role in ("management", "approver"):
            return _result("act", "ok", "T0")
        return _result("refuse", "role")
    if actor.role == "management" and intent in CHANGE_INTENTS | {"undo"}:
        return _result("refuse", "role")
    if intent == "undo":
        if not _is_confident(entities):
            return _result("ask", "low_confidence")
        if view.undo_unclear:  # never reverse something they may not have meant
            return _result("ask", "missing:booking")
        if view.undo_choices > 1:
            return _result("ask", "which_request")
        return _decide_undo(actor, view.undo_target)
    if intent not in BOOKING_INTENTS:
        return _result("ask", "unclear")
    return _decide_booking(intent, entities, amount, view)


def _decide_undo(actor, target) -> Decision:
    if target is None:
        return _result("refuse", "nothing_to_undo")
    if not target.reversible:
        return _result("refuse", "not_reversible")
    if actor.role != "approver" and actor.staff_id != target.staff_id:
        return _result("refuse", "not_your_action")
    if not target.auto:
        return _result("escalate", "undo_needs_human")
    if target.age_minutes > UNDO_MINUTES:
        return _result("escalate", "undo_expired")
    return _result("act", "ok", "T1")


def _missing_field(intent, entities, amount, view) -> str | None:
    if len(view.matches) != 1:
        return "booking"
    booking = view.matches[0]
    if intent == "add_charge":
        if amount is None:
            return "amount"
        if not str(entities.get("reason") or "").strip():
            return "reason"
    if intent == "bed_move":
        if entities.get("to_bed") is None:
            return "to_bed"
        # A bed the staff named must be one the booking holds; unnamed is fine only if there is one.
        named = entities.get("from_bed")
        wrong = named is not None and _number(named) not in {bed.number for bed in booking.beds}
        if wrong or (named is None and len(booking.beds) != 1):
            return "from_bed"
    if intent == "locker_reset":
        named = entities.get("locker")
        if (named is not None and _number(named) is None) or (named is None and len(booking.lockers) > 1):
            return "locker"
    return None


def _asks_who_approved(intent, entities) -> bool:
    return intent == "checkin_diagnose" and bool(entities.get("asks_approver"))


def _decide_booking(intent, entities, amount, view) -> Decision:
    # 15: never guess
    missing = _missing_field(intent, entities, amount, view)
    if missing == "booking" and _asks_who_approved(intent, entities) and entities.get("bulk"):
        return _result("escalate", "approval_question")  # about several bookings: there is not one to pick
    if missing:
        return _result("ask", f"missing:{missing}")
    if not _is_confident(entities):
        return _result("ask", "low_confidence")
    booking = view.matches[0]
    # 16-18: the state of the booking
    if booking.hold:
        return _result("escalate", "guest_hold")
    if intent in CHANGE_INTENTS and booking.status in ("checked_out", "cancelled"):
        return _result("refuse", "booking_closed")
    if intent == "locker_reset" and booking.status != "checked_in":
        return _result("refuse", "not_checked_in")
    if intent in BLOCKED_BY_OTA_LOCK and booking.ota_ref:
        return _result("escalate", "ota_locked")

    if intent == "add_charge":
        return _decide_charge(amount, entities, view)
    if intent == "bed_move":
        return _decide_move(entities, booking, view)
    if intent == "locker_reset":
        return _decide_locker(entities, booking, view)
    if intent == "id_upload_issue":
        return _decide_id_upload(booking, view)
    if intent == "payment_stuck":
        return _decide_payment(view)
    if intent == "early_checkin_approve":
        return _decide_early_checkin(view.checkin)
    if _asks_who_approved(intent, entities):
        return _result("escalate", "approval_question")
    return _result("act", "ok", "T0")


def _automatic(view) -> Decision:
    """A change the agent may make alone, unless it has already been too busy (rule 27)."""
    if (view.booking_changes_last_hour >= BOOKING_CHANGES_PER_HOUR
            or view.staff_changes_today >= STAFF_CHANGES_PER_DAY):  # fmt: skip
        return _result("escalate", "rate_limit", "T1")
    return _result("act", "ok", "T1")


def reason_words(reason) -> set:
    return {w.strip(".,!?") for w in str(reason or "").casefold().split()} - {
        "charge",
        "charges",
        "ka",
        "ke",
        "ki",
    }


def _already_charged(amount, entities, view) -> bool:
    wanted = reason_words(entities.get("reason"))
    return any(c.amount == amount and reason_words(c.reason) == wanted for c in view.charges_today)


def _decide_charge(amount, entities, view) -> Decision:
    # 20-24
    if amount == 0:
        return _result("ask", "missing:amount")
    if amount >= LIKELY_TYPO and not entities.get("amount_confirmed"):
        return _result("ask", "confirm_amount")
    if amount > APPROVER_CAP:
        return _result("escalate", "above_cap", "T3")
    # 22a: the same charge twice in a day is more likely a mistake than a second sale
    if not entities.get("repeat_confirmed") and _already_charged(amount, entities, view):
        return _result("ask", "repeat_charge")
    if amount > AUTO_CAP:
        return _result("confirm", "needs_approver", "T2")
    if view.auto_total_today + amount > AUTO_CAP:
        return _result("escalate", "cumulative_cap", "T2")
    return _automatic(view)


def _decide_move(entities, booking, view) -> Decision:
    target = view.target_bed
    # 19: gender comes before availability, so a forbidden dorm is never offered as "try another bed"
    if target and target.exists and target.room_gender in ("male", "female"):
        if target.room_gender != booking.guest_gender:
            return _result("escalate", "gender_dorm", "T3")
    if target and target.assumed:  # never guess where someone is to be moved
        return _result("ask", "missing:to_bed")
    # 25
    if not target or not target.exists or not target.free:
        return _result("ask", "bed_unavailable")
    if entities.get("wants_lower") and not target.is_lower:
        return _result("ask", "bed_unavailable")
    # 26: same dorm type is automatic
    named = _number(entities.get("from_bed"))
    source = next(b for b in booking.beds if named in (None, b.number))
    if (target.room_gender, target.bed_class) != (source.room_gender, source.bed_class):
        return _result("confirm", "needs_approver", "T2")
    return _automatic(view)


def _decide_locker(entities, booking, view) -> Decision:
    number = _number(entities.get("locker"))
    locker = next((k for k in booking.lockers if number is None or k.number == number), None)
    if locker is None:
        return _result("refuse", "no_locker")
    if locker.status == "battery_dead":
        return _result("escalate", "locker_battery")
    if locker.status == "wrong_assignment":
        return _result("escalate", "locker_wrong_assignment")
    return _automatic(view)


def _decide_id_upload(booking, view) -> Decision:
    if booking.id_status != "failed":
        return _result("act", "nothing_to_do", "T0")
    if booking.id_error == "booking_pending":
        return _result("act", "id_blocked_by_booking", "T0")
    if booking.id_error == "foreign_id_rejected":
        return _result("escalate", "id_foreign_rejected") if booking.id_retries else _automatic(view)
    if booking.id_error in CLEARABLE_ID_ERRORS:
        return _automatic(view)
    return _result("escalate", "id_backend_fault")


def _decide_payment(view) -> Decision:
    gateway = view.payment.gateway_status
    if gateway != "captured":
        return _result("escalate", f"payment_{gateway}")
    if view.payment.booking_status != "pending":
        return _result("act", "nothing_to_do", "T0")
    return _automatic(view)


def _decide_early_checkin(checkin) -> Decision:
    if checkin.blocker is None:
        return _result("act", "nothing_to_do", "T0")
    if checkin.blocker not in ("not_approved", "wrong_date"):
        return _result("act", "checkin_blocked", "T0")
    return _result("confirm", "needs_approver", "T2")
