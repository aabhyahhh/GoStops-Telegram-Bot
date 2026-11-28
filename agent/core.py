"""The agent's front door. For now only what goes in and what comes out; the pipeline arrives in T4."""

from dataclasses import dataclass
from datetime import datetime

DECISIONS = {"ignore", "ask", "act", "confirm", "escalate", "refuse"}


class LLMUnavailable(Exception):
    """The model cannot be reached; the message has to be queued and replayed."""


@dataclass(frozen=True)
class Event:
    """One incoming message or button tap, already normalised by an adapter (Telegram, CLI or eval)."""

    update_id: int
    message_id: int
    chat: str  # "hostel", "dm" or "unlisted"
    group_hostel: str | None
    sender: str  # a staff id, "unknown" or "bot"
    kind: str  # text, voice, photo, sticker, forward, edit or tap_*
    text: str
    sent_at: datetime
    received_at: datetime


@dataclass(frozen=True)
class Reply:
    decision: str
    tier: str | None = None
    text: str = ""
    asked: str | None = None  # what a question is about: "booking", "amount", ...
    priority: str | None = None
    cause: str | None = None
    claims_done: bool = False  # the text tells staff a change has been made

    def __post_init__(self):
        if self.decision not in DECISIONS:
            raise ValueError(f"unknown decision {self.decision!r}")
