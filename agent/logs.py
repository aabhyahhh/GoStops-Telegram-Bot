"""The activity log: where it goes, and what may be written in it.

Every logger's name starts with "gostops". Anything that came from the chat or the model goes through
`safe` first. Keys and tokens are removed from every line, tracebacks included.
"""

import json
import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "bot.log"
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LARGEST_FILE, OLD_FILES = 1_000_000, 5
LONGEST = 200  # characters of one message or one set of tool arguments
SECRETS = re.compile(r"gsk_[A-Za-z0-9]{16,}|\d{6,}:[A-Za-z0-9_-]{30,}")  # Groq key, Telegram bot token
# Email addresses, phone and ID numbers (nine digits or more, spaced or not) and passport numbers.
# Booking IDs, amounts, rooms and dates are shorter, so they stay readable.
PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|(?<![A-Za-z0-9])\+?\d(?:[ -]?\d){8,}|\b[A-Z]\d{7}\b")


def safe(value) -> str:
    """One printable line with private numbers hidden: chat text cannot forge a log line."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = "".join(ch for ch in " ".join(text.split()) if ch.isprintable())
    text = PRIVATE.sub("[hidden]", text)  # before cutting, so half a number is never left behind
    return text if len(text) <= LONGEST else text[: LONGEST - 1] + "…"


class _NoSecrets(logging.Formatter):
    def format(self, record):
        return SECRETS.sub("[secret]", super().format(record))


def configure(path=None, *, stream=None) -> None:
    """Log to the terminal (`stream`, by default stderr) and, with `path`, to a file that rotates."""
    handlers = [logging.StreamHandler(stream)]
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(path, maxBytes=LARGEST_FILE, backupCount=OLD_FILES, encoding="utf-8",
                                errors="backslashreplace")  # fmt: skip
        )
    for handler in handlers:
        handler.setFormatter(_NoSecrets(FORMAT))
    logging.basicConfig(level=logging.INFO, handlers=handlers)
    # These log every request URL, and Telegram's URLs contain the bot token.
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
