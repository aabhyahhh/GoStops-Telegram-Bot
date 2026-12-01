"""A console chat with the same agent, for trying it without Telegram.

python -m agent.cli --hostel H1 --as staff
"""

import argparse
import json
import os
import sys
from datetime import datetime

from dotenv import load_dotenv

from agent import buttons, core, db, lessons, logs
from mock import faults, seed

HELP = ("Type a message as you would in the hostel group. Commands: /forward TEXT, /yes, /approve N, "
        "/reject N, /undo, /up, /down, /help, /quit")  # fmt: skip
ROLES = ("staff", "approver", "management", "unknown")


def chat(lines, out, conn, agent, toolbox, *, hostel: str, sender: str, now) -> None:
    """Each line is a message or a command. Replies and ops cards are printed to `out`."""
    count, last_request, last_undo, last_yes = 0, None, None, None

    def say_(text):
        print(text, file=out, flush=True)

    def show(event, reply):
        """The reply, any cards, and what can be pressed next."""
        nonlocal last_request, last_undo, last_yes
        after = buttons.follow_up(conn, event)
        last_request, last_undo = after.request_id, after.undo_action or last_undo
        silent = reply is None or reply.decision == "ignore"
        say_("agent: (no reply)" if silent else f"agent [{reply.decision}]: {reply.text}")
        for card_id, card in after.cards:
            say_(f"--- posted to the ops group ---\n{card}\n(/approve {card_id} or /reject {card_id})")
        if after.undo_action:
            say_("(/undo to reverse that change)")
        if yes := next((data for data, label in after.choices if label == "Yes"), None):
            last_yes = yes
            say_("(/yes to act on it)")

    for line in lines:
        text = line.strip()
        if not text:
            continue
        if text == "/quit":
            return
        kind = "text"
        if text.startswith("/forward ") and text[len("/forward "):].strip():
            kind, text = "forward", text[len("/forward "):].strip()
        elif text.startswith("/"):
            command, _, number = text[1:].partition(" ")
            data = {"approve": f"approve:{number}", "reject": f"reject:{number}", "undo": f"undo:{last_undo}",
                    "yes": last_yes, "up": f"up:{last_request}",
                    "down": f"down:{last_request}"}.get(command)  # fmt: skip
            if data is None:
                say_(HELP)
                continue
            pressed = buttons.press(conn, toolbox, sender, data, now(), agent=agent)
            say_(f"({pressed.notice})")
            if pressed.post:
                say_(f"agent, in the thread: {pressed.post[2]}")
            if pressed.card:
                card_id, card = pressed.card
                say_(f"--- posted to the ops group ---\n{card}\n(/approve {card_id} or /reject {card_id})")
            if pressed.answer:  # a choice that was pressed is answered like a message
                show(*pressed.answer)
            continue
        count += 1
        event = core.Event(count, count, "hostel", hostel, sender, kind, text, now(), now())
        try:
            for earlier, answer in agent.catch_up(now(), event):  # anything saved earlier goes first
                show(earlier, answer)
        except Exception as error:  # keep the conversation open, and say what broke
            say_(f"error: {type(error).__name__}: {error}")
        try:
            show(event, agent.handle(event))
        except Exception as error:
            say_(f"error: {type(error).__name__}: {error}")


def _sender(hostel: str, role: str) -> str:
    if role == "unknown":
        return "unknown"
    for person in json.loads(seed.STAFF_FILE.read_text())["staff"]:
        if person["role"] == role and person["hostel"] in (hostel, "*"):
            return person["id"]
    sys.exit(f"the mock staff list has no {role} for {hostel}")


def _typed():
    while True:
        try:
            yield input("you> " if sys.stdin.isatty() else "")
        except (EOFError, KeyboardInterrupt):
            return


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the hostel ops agent over mock data.")
    parser.add_argument("--hostel", choices=sorted(seed.HOSTELS), default="H1")
    parser.add_argument("--as", dest="role", choices=ROLES, default="staff", help="who you are")
    parser.add_argument("--logs", action="store_true", help="also print the activity log (to stderr)")
    args = parser.parse_args()
    if args.logs:
        logs.configure()
    sender = _sender(args.hostel, args.role)
    load_dotenv()
    conn = db.connect()
    seed.build(conn, today=core.today(datetime.now(core.IST)))
    toolbox = faults.Toolbox(conn)
    try:
        agent = core.Agent(conn, toolbox, core.groq_llm(os.environ), os.environ.get("AGENT_VERSION") or "v0")
    except (core.ConfigError, ValueError) as error:
        sys.exit(str(error))
    taught = lessons.open_store(lessons.STORE)
    agent.lessons = lambda hostel: lessons.approved(taught, hostel)
    print(f"{seed.HOSTELS[args.hostel]} (mock data, fresh each run). You are {args.role}. "
          f"Agent {agent.version}.\n{HELP}", flush=True)  # fmt: skip
    chat(_typed(), sys.stdout, conn, agent, toolbox, hostel=args.hostel, sender=sender,
         now=lambda: datetime.now(core.IST))  # fmt: skip


if __name__ == "__main__":
    main()
