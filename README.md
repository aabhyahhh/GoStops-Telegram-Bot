# Hostel Ops Agent

A Telegram agent for hostel ground staff. It handles tech and operations requests through tools over a **mock**
bookings database, sends to a human what it must not do alone, and logs every request.
Behaviour is defined in [SPEC.md](SPEC.md).

**Work in progress.** The only agent built so far is `v0`, the baseline for measuring improvement. It has **no
permission gate and no read-back check**, so it will make changes that later versions must refuse or send to a
person. All data is invented.

## Setup

Needs Python 3.11 or newer.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

| Key in `.env` | Needed for |
|---|---|
| `GROQ_API_KEY`, `LLM_MODEL` | the CLI, the bot and live eval runs |
| `TELEGRAM_BOT_TOKEN`, `OPS_CHAT_ID` | the bot only |
| `AGENT_VERSION` | optional; empty means `v0` |

## Without any key

```sh
make test lint
make smoke        # replays recorded model answers over 10 cases
```

## Try it in the terminal

```sh
.venv/bin/python -m agent.cli --hostel H1 --as staff
```

`--as` takes `staff`, `approver`, `management` or `unknown`. Type a message as you would in the hostel group.
`/approve N`, `/reject N`, `/undo`, `/up` and `/down` stand in for the Telegram buttons, and `/quit` leaves.
The mock data starts fresh on every run. For now, every message is read on its own, so a reply to the agent's
question is not yet joined to the question.

## Run the Telegram bot

1. Create a bot with @BotFather. Turn **privacy mode off** (`/setprivacy`, then Disable) so it can read group
   messages. If the bot was already in a group, remove it and add it again.
2. Add it to two groups: one for a hostel's staff and one for the ops team.
3. Set `OPS_CHAT_ID` in `.env` to the ops group's ID.
4. Create `mock/staff.local.json` (it is gitignored) with your own IDs. Replace both numbers:

```json
{
  "staff": [{"id": "a1", "telegram_id": 111111111, "name": "Your name", "role": "approver", "hostel": "*"}],
  "chats": {"-1000000000000": "H1"}
}
```

5. Start it:

```sh
.venv/bin/python -m agent.bot
```

The startup log lists the hostel groups it listens to. It ignores every other group, and it skips messages sent
while it was off. The mock data is rebuilt on every start, and buttons on messages from an earlier run stop
working.

### "Another copy of this bot is already running"

Telegram lets only one program at a time read a bot's messages, so run one copy.

- **Same machine:** a second copy stops at once with **"Another copy of this bot is already running on this
  machine"**, before it touches the running copy's database. Stop the first one, then start again.
- **Another machine with the same token:** Telegram answers with a `Conflict` error
  (`terminated by other getUpdates request`). A copy that receives it logs **"Another copy of this bot is
  already running with the same token"** and stops. In our test **both copies received it and both stopped**.
  This is deliberate: two live copies would each get a random share of the messages and answer from separate
  databases. Stop the other one, then start yours again.
