"""The Telegram adapter: updates in, the agent's words out. Nothing is decided here.

python -m agent.bot        (needs GROQ_API_KEY, LLM_MODEL, TELEGRAM_BOT_TOKEN and OPS_CHAT_ID in .env)
"""

import asyncio
import html
import json
import logging
import os
import re
import secrets
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, NetworkError, RetryAfter
from telegram.ext import Application, CallbackQueryHandler, MessageHandler, filters

from agent import buttons, core, db, lessons, logs, memory
from agent.replies import say
from mock import faults, seed

SEND_ATTEMPTS = 3
RETRY_SECONDS = 60  # how often messages saved during a model outage are tried again
LONGEST_MESSAGE = 4000  # Telegram rejects more than 4096 characters
ROOT = Path(__file__).resolve().parent.parent
LIVE_DB = ROOT / "gostops-live.db"
HISTORY = ROOT / "logs" / "history"  # earlier runs' databases, kept for the weekly report (gitignored)
log = logging.getLogger("gostops.bot")

# What Telegram shows in bold: a card's title, and the agent's own field names where its wording puts them.
BOLD = re.compile(
    r"^(?:Card #\d+.*"
    r"|(?:Hostel|From|Message|Type|Booking|Room|Guest|Locker|From bed|To room|To bed|Amount|Reason|Notes"
    r"|Found|Charged today|Why|Suggested|Deadline|Done|Not done|Ho gaya|Nahi hua|हो गया|नहीं हुआ):)"
    r"|(?<=[.।] )(?:Cause|Wajah|वजह):",  # the cause, in the middle of a reply
    re.MULTILINE,
)


def to_html(text: str) -> str:
    """Everything is escaped first, so a "<b>" typed into the chat stays four ordinary characters."""
    return BOLD.sub(r"<b>\g<0></b>", html.escape(text, quote=False))


def telegram_sender(telegram_bot):
    """The `send` the Adapter uses, over a real telegram.Bot."""

    async def send(chat_id, text, reply_to=None, buttons=()):
        keyboard = [
            [InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in buttons
        ]
        message = await telegram_bot.send_message(
            chat_id=chat_id,
            text=to_html(text),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
            reply_parameters=ReplyParameters(reply_to, allow_sending_without_reply=True)
            if reply_to
            else None,
        )
        return getattr(message, "message_id", None)

    return send


def settings(env) -> tuple[str, int]:
    for name in ("TELEGRAM_BOT_TOKEN", "OPS_CHAT_ID"):
        if not env.get(name):
            sys.exit(f"{name} is not set. See .env.example.")
    return env["TELEGRAM_BOT_TOKEN"], int(env["OPS_CHAT_ID"])


def dev_chat_of(env) -> int | None:
    """Where alerts go. Optional: with none set, none are sent."""
    if not (written := env.get("DEV_CHAT_ID")):
        return None
    try:
        return int(written)
    except ValueError:
        sys.exit("DEV_CHAT_ID must be a chat's number. See .env.example.")


def archive(live_db: Path, history: Path, now: datetime) -> Path | None:
    """Move an earlier run's database out of the way, keeping it. Never onto one already kept."""
    if not live_db.exists():
        return None
    history.mkdir(parents=True, exist_ok=True)
    stem = f"live-{now:%Y%m%d-%H%M%S}"
    kept, number = history / f"{stem}.db", 2
    while kept.exists():
        kept, number = history / f"{stem}-{number}.db", number + 1
    journal = live_db.with_name(live_db.name + "-journal")  # an unfinished write, if the last run was killed
    if journal.exists():
        journal.rename(kept.with_name(kept.name + "-journal"))
    live_db.rename(kept)
    return kept


def report_setup(conn, local_staff: Path, ops_chat: int) -> None:
    """Say at startup what the bot listens to: a group that is not set up is ignored without a word."""
    if not local_staff.exists():
        log.warning(
            "mock/staff.local.json is missing, so your own Telegram groups and IDs are not set up and "
            "the bot will ignore them. See README."
        )
    groups = conn.execute("SELECT id, chat_id FROM hostels WHERE chat_id IS NOT NULL ORDER BY id")
    listening = ", ".join(f"{row['id']} {row['chat_id']}" for row in groups)
    log.info("hostel groups: %s; ops group %s", listening, ops_chat)


def _kind(message, edited: bool) -> str | None:
    """The kind of message, or None for things that are not messages from a person (joins, pins, ...)."""
    if edited:
        return "edit"
    if message.voice or message.audio or message.video_note:
        return "voice"
    if message.sticker:
        return "sticker"
    if message.forward_origin:
        return "forward"
    if message.photo or message.document or message.video:
        return "photo"
    return "text" if message.text else None


def _replied_to(message) -> int | None:
    """The message this one replies to. In a forum topic Telegram marks every message as a reply to the
    topic's first, service message, which is nobody replying to anything."""
    replied = message.reply_to_message
    if replied is None or replied.forum_topic_created:
        return None
    return replied.message_id


def _decision_buttons(card_id: int) -> list:
    return [[("Approve", f"approve:{card_id}"), ("Reject", f"reject:{card_id}")]]


class Adapter:
    """`send(chat_id, text, reply_to=None, buttons=rows)` does the actual sending."""

    def __init__(self, conn, agent, toolbox, *, ops_chat: int, send, now, sleep=asyncio.sleep,
                 dev_chat: int | None = None):  # fmt: skip
        self.conn, self.agent, self.toolbox = conn, agent, toolbox
        self.dev_chat, self.alerted = dev_chat, set()
        self.ops_chat, self.send, self.now, self.sleep = ops_chat, send, now, sleep
        self.seen = set()
        # The retry timer is a task of its own: it must not run saved messages in the middle of a new one.
        self.turn = asyncio.Lock()
        # On every button: a restart rebuilds the data, so an old card 1 must not decide the new card 1.
        self.session = secrets.token_hex(4)

    def _staff(self, telegram_id: int) -> str:
        row = self.conn.execute("SELECT id FROM staff WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return row["id"] if row else "unknown"

    def _place(self, chat_id: int) -> str:
        row = self.conn.execute("SELECT id FROM hostels WHERE chat_id = ?", (chat_id,)).fetchone()
        return row["id"] if row else "a private chat"

    def event_from(self, update: Update) -> core.Event | None:
        """None for anything the agent must not see: other chats, bots, ops talk, service messages."""
        message = update.effective_message
        if message is None or message.from_user is None or message.from_user.is_bot:
            return None
        hostel = self.conn.execute("SELECT id FROM hostels WHERE chat_id = ?", (message.chat.id,)).fetchone()
        private = message.chat.type == "private"
        if message.chat.id == self.ops_chat:
            log.info("[u%s] ignored a message in the ops group: only buttons count there", update.update_id)
            return None
        if hostel is None and not private:
            log.info("[u%s] ignored a message from a group that is not set up (chat %s)", update.update_id,
                     message.chat.id)  # fmt: skip
            return None
        kind = _kind(message, update.edited_message is not None)
        if kind is None:
            return None
        return core.Event(
            update_id=update.update_id,
            message_id=message.message_id,
            chat="hostel" if hostel else "dm",
            group_hostel=hostel["id"] if hostel else None,
            sender=self._staff(message.from_user.id),
            kind=kind,
            text=message.text or message.caption or "",
            sent_at=(message.edit_date or message.date).astimezone(core.IST),
            received_at=self.now(),
            chat_id=message.chat.id,
            reply_to=_replied_to(message),
        )

    async def on_message(self, update: Update, context=None) -> None:
        event = self.event_from(update)
        if event is None:
            return
        if event.update_id in self.seen:
            log.info("[u%s] already handled: Telegram delivered it again", event.update_id)
            return
        self.seen.add(event.update_id)
        async with self.turn:
            await self._catch_up(event)  # anything saved earlier goes first
            await self._handle(event)

    async def _handle(self, event: core.Event) -> None:
        try:
            reply = self.agent.handle(event)
        except Exception:  # whatever broke, the person who asked must not be left in silence
            log.exception("could not handle update %s", event.update_id)
            await self._deliver(event.chat_id, say("english", "error"), reply_to=event.message_id)
            return
        if reply is not None:  # None: handled before, nothing to say
            await self._respond(event, reply)

    async def retry(self) -> None:
        """The timer's turn: run what was saved while the model was down."""
        async with self.turn:
            await self._catch_up()

    async def _catch_up(self, incoming: core.Event | None = None) -> None:
        """Each reply is sent as it is made. Trouble here never stops what comes next."""
        try:
            for earlier, reply in self.agent.catch_up(self.now(), incoming):
                await self._respond(earlier, reply)
        except Exception:
            log.exception("could not retry the saved messages")

    async def retry_every(self, seconds: float) -> None:
        while True:
            await asyncio.sleep(seconds)
            await self.retry()
            await self.alert()

    async def alert(self) -> None:
        """Send the developer chat each new alert on this run's log, once. Trouble here is only logged."""
        if self.dev_chat is None:
            return
        try:
            from eval import report  # only here: answering staff never needs the eval harness

            for found in report.alerts_of([(LIVE_DB.name, self.conn)], self.now()):
                if found.key in self.alerted:
                    continue
                if await self._deliver(self.dev_chat, f"ALERT: {found.text}") is not False:
                    self.alerted.add(found.key)
        except Exception:
            log.exception("could not check for alerts")

    async def _respond(self, event: core.Event, reply: core.Reply) -> None:
        """The reply in the thread with its buttons, and any new cards in the ops group."""
        after = buttons.follow_up(self.conn, event)
        if reply.decision != "ignore" and reply.text:
            rows = [[(label, data)] for data, label in after.choices]
            if after.undo_action:
                rows.append([("Undo", f"undo:{after.undo_action}")])
            rows.append([("👍", f"up:{after.request_id}"), ("👎", f"down:{after.request_id}")])
            sent = await self._deliver(event.chat_id, reply.text, reply_to=event.message_id, rows=rows,
                                       request_id=after.request_id)  # fmt: skip
            if type(sent) is int:  # so that a Telegram Reply to this message finds its question
                for request_id in after.asked:
                    memory.sent(self.conn, request_id, sent)
        for card_id, text in after.cards:
            await self._deliver(self.ops_chat, text, rows=_decision_buttons(card_id),
                                request_id=after.request_id)  # fmt: skip

    async def on_button(self, update: Update, context=None) -> None:
        query = update.callback_query
        data, _, session = (query.data or "").rpartition("@")
        if session != self.session:
            log.info("ignored a button from an earlier run of the bot (%s)", logs.safe(data))
            await query.answer(say("english", "tap.missing"), show_alert=True)
            return
        try:
            sender = self._staff(query.from_user.id)
            pressed = buttons.press(self.conn, self.toolbox, sender, data, self.now(), agent=self.agent)
        except Exception:
            log.exception("could not handle a button press")
            await query.answer(say("english", "error"), show_alert=True)
            return
        await query.answer(pressed.notice, show_alert=pressed.alert)
        if pressed.close:
            try:
                await query.edit_message_reply_markup(reply_markup=None)
            except (BadRequest, NetworkError):
                log.warning("could not remove the buttons from a message")
        if pressed.post:
            chat, reply_to, text = pressed.post
            await self._deliver(chat, text, reply_to=reply_to, request_id=pressed.request)
        if pressed.card:
            card_id, text = pressed.card
            await self._deliver(self.ops_chat, text, rows=_decision_buttons(card_id),
                                request_id=pressed.request)  # fmt: skip
        if pressed.answer:
            await self._respond(*pressed.answer)

    async def _deliver(self, chat_id, text, *, reply_to=None, rows=(), request_id=None):
        """Send, retrying network trouble. A message Telegram rejects is not retried. Returns the sent
        message's ID (True if the sender gives none), or False if it was not delivered."""
        where = "ops group" if chat_id == self.ops_chat else self._place(chat_id)
        text = buttons.shorten(text, LONGEST_MESSAGE)
        rows = [[(label, f"{data}@{self.session}") for label, data in row] for row in rows]
        for attempt in range(SEND_ATTEMPTS):
            try:
                sent = await self.send(chat_id, text, reply_to=reply_to, buttons=rows)
                log.info("sent to %s (request #%s)", where, request_id or "-")
                return True if sent is None else sent
            except BadRequest as error:  # a subclass of NetworkError, so it has to come first
                log.error("Telegram rejected a message: %s", error)
                break
            except RetryAfter as error:
                asked = error.retry_after  # seconds today, a timedelta in a later library version
                wait, problem = asked.total_seconds() if hasattr(asked, "total_seconds") else asked, error
            except NetworkError as error:
                wait, problem = 2**attempt, error
            if attempt < SEND_ATTEMPTS - 1:
                log.warning("could not send to %s (%s): retrying in %ss", where, type(problem).__name__, wait)
                await self.sleep(wait)
        log.error("undelivered message to chat %s", chat_id)
        if request_id is not None:
            row = self.conn.execute("SELECT flags FROM requests WHERE id = ?", (request_id,)).fetchone()
            flags = json.loads(row["flags"]) if row["flags"] else []
            db.update(self.conn, "requests", request_id, flags=[*flags, "undelivered"])
        return False


async def on_error(update, context) -> None:
    if isinstance(context.error, Conflict):
        log.error(
            "Another copy of this bot is already running with the same token, so this one is stopping. "
            "Make sure only one is started, then start it again."
        )
        context.application.stop_running()
        return
    log.error("Telegram error", exc_info=context.error)


def main() -> None:
    load_dotenv(ROOT / ".env")
    logs.configure(logs.LOG_FILE)
    token, ops_chat = settings(os.environ)
    dev_chat = dev_chat_of(os.environ)
    # Taken first: a second copy that rebuilt the database would leave the first unable to write to it.
    lock = db.claim(LIVE_DB.with_suffix(".lock"))  # held until this process ends
    if lock is None:
        sys.exit("Another copy of this bot is already running on this machine. Stop it, then start again.")
    # The mock world starts fresh every time the bot starts; the last run's log is kept for the weekly report.
    if kept := archive(LIVE_DB, HISTORY, datetime.now(core.IST)):
        log.info("the last run's log is kept in %s", kept.name)
    conn = db.connect(LIVE_DB)
    seed.build(conn, today=core.today(datetime.now(core.IST)), local_staff=seed.LOCAL_STAFF_FILE)
    db.mark_run(conn)  # the file is renamed at the next start: lessons and reports go by this mark
    log.info("this run's log is %s", db.run_of(conn))
    report_setup(conn, seed.LOCAL_STAFF_FILE, ops_chat)
    toolbox = faults.Toolbox(conn)
    try:
        agent = core.Agent(conn, toolbox, core.groq_llm(os.environ), os.environ.get("AGENT_VERSION") or "v0")
    except (core.ConfigError, ValueError) as error:
        sys.exit(str(error))
    taught = lessons.open_store(lessons.STORE)  # read at each message: approve and rollback hold at once
    agent.lessons = lambda hostel: lessons.approved(taught, hostel)
    # A plain timer, no job queue: both run on the bot's own loop, after `adapter` below exists.
    async def start_retrying(app) -> None:
        app.bot_data["retrying"] = asyncio.create_task(adapter.retry_every(RETRY_SECONDS))

    async def stop_retrying(app) -> None:
        if task := app.bot_data.get("retrying"):
            task.cancel()

    builder = Application.builder().token(token).post_init(start_retrying).post_stop(stop_retrying)
    application = builder.build()

    log.info("alerts %s", "go to the developer chat" if dev_chat else "are not sent: DEV_CHAT_ID is not set")
    adapter = Adapter(conn, agent, toolbox, ops_chat=ops_chat, send=telegram_sender(application.bot),
                      now=lambda: datetime.now(core.IST), dev_chat=dev_chat)  # fmt: skip
    # Handlers run one at a time, in order: the database and each chat see one message after another.
    application.add_handler(MessageHandler(filters.ALL, adapter.on_message))
    application.add_handler(CallbackQueryHandler(adapter.on_button))
    application.add_error_handler(on_error)
    log.info("agent %s is listening. Mock data only. Press Ctrl+C to stop.", agent.version)
    log.info("this log is also saved to %s", logs.LOG_FILE.relative_to(ROOT))
    # Messages sent while the bot was off are skipped: the mock world they were about is gone.
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
