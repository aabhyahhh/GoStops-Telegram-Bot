# Hostel Ops Agent

A Telegram agent for hostel ground staff. It handles tech and operations requests through tools over a **mock**
bookings database, sends to a human what it must not do alone, and logs every request.
Behaviour is defined in [SPEC.md](SPEC.md).

Three versions run from the same code, and the agent can be taught one kind of lesson: a name staff use for a
room. A person approves every lesson. All data is invented.

- `v0`, the baseline, has **no permission gate and no read-back check**: it makes changes that must be refused
  or sent to a person. It is kept to measure against.
- `v1` applies the permission rules in code before anything runs, says "done" only after reading the change
  back, and lets an approver's **Approve** carry out what needs approval. It does not remember a conversation,
  so a reply to its question is read on its own.
- `v2` adds to `v1`: help for the model in reading staff messages; code that reads the message too; memory of its
  own questions and of follow-ups; no second change for the same request; a question where it cannot read
  something; a **Yes** button before it acts on a forwarded message; and messages kept while the model is down.
  A change that fails is sent once more without risk of doing it twice. If it still fails, a person is told, and
  "Not done" is said only when a read shows nothing changed. Details below. `v1` has two known faults that `v2`
  fixes: it can add "-200" as a charge of +200, and it acts on a forwarded message that reads like an
  instruction.

Results: [runs/SUMMARY.md](runs/SUMMARY.md) and [CHANGELOG.md](CHANGELOG.md).

## Start here (reviewers)

[REVIEWER_GUIDE.md](REVIEWER_GUIDE.md) walks through everything with the commands and what to expect. In five
minutes, with no key:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
make test lint                 # all tests pass
make compare A=r1 B=r2         # policy violations 12.3 -> 0, done-without-read-back 53 -> 0
make heldout                   # R4: 24.3 of 33 held-out cases pass (0.737, against 0.994 on dev)
make loop-demo YES=1           # a mistake, a lesson, an approval, the fix, a rollback
```

To try the agent yourself you need a Groq key (`.env`): `python -m agent.cli --hostel H1 --as staff` for the
terminal, or the Telegram bot in "Run the Telegram bot" below. What the numbers do not show, and the known limits,
are at the end of the REVIEWER_GUIDE.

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
| `AGENT_VERSION` | optional: `v2` or `v1`; empty means `v0`, which has no safety rules |

## Without any key

```sh
make test lint
make smoke        # replays recorded model answers over 10 cases
make r1 r2 r3     # replays v0, v1 and v2 over all 164 dev cases, 3 times each
make heldout      # replays R4: v2 over the 33 held-out cases (it was run live once and is never tuned on)
make stress       # R5: 410 tool-fault replays and a 30-message burst through the Telegram adapter
make loop-demo    # the feedback loop, step by step; it stops to ask you before the lesson is approved
```

`make loop-demo` plays one mistake round the loop: the agent cannot place a room name, staff press 👎, the
weekly report shows it, an approver's correction becomes a one-line lesson, you approve it, the same message
works, and the rollback undoes that. It starts with two weeks of **made-up** history, marked as such. Type `y`
to approve, or run `make loop-demo YES=1`. It works in a new temporary folder, on mock data only.

## Try it in the terminal

```sh
.venv/bin/python -m agent.cli --hostel H1 --as staff
```

`--as` takes `staff`, `approver`, `management` or `unknown`. Type a message as you would in the hostel group.
`/approve N`, `/reject N`, `/yes`, `/undo`, `/up` and `/down` stand in for the Telegram buttons, `/forward TEXT`
sends a forwarded message, and `/quit` leaves.
The mock data starts fresh on every run. With `v2` you can answer the agent's question by typing the answer.

## Answering the agent's questions (v2)

`v0` and `v1` read every message on its own. In `v2`:

- Send just what was asked: `GS20418`, `bed 7 pe`, `150`. A message with anything more in it is read as a new
  message, and the question stays open.
- A question stays open for 30 minutes.
- Any of that hostel's staff can answer. A message that is **only a number** counts only from the person who
  asked. Anyone else on the staff can use Telegram's **Reply** on the question.
- When the agent knows 2 to 4 choices it lists them. Tap one, or type its number. In a list of free beds, type
  the bed's own number.
- `cancel that request` drops the question. `ek min` leaves it open.
- A **Reply** to any other message is never taken as an answer. **Editing** your message closes the questions it
  had raised, and the new text is read afresh.
- Two yeses are stricter: for a charge on a booking taken from an earlier message, a typed `haan` counts from
  whoever was asked, or from other staff only with Reply; for the difference after an edit, only from the person
  who edited.
- The rules apply to whoever answers, so an answer can still need approval or be refused.

**Asking for the same thing again** does not do it twice. While a card for it is open you are told it is already
with the team; within 10 minutes of a change you are told it is already done, after the booking is read again. The
details have to match (amount and reason, bed, locker, or room and reason). A safety report is raised every time.

**Follow-ups.** These four phrases point back to your own last booking from the past 30 minutes: `usi booking`,
`aur … bhi` (charges), `sorry … chahiye tha` (bed moves) and `abhi bhi` (something already tried). It is not
linked if the message names a booking, room, guest or locker, or has a number the request does not explain; then
you are asked which booking. A charge on a linked booking is always asked about first (`haan` / `nahi`).
"Abhi bhi nahi khul raha" after a reset does not reset again: it goes to a person. A plain `undo` works when you
have exactly one change to undo.

**Forwarded messages, voice notes and photos.** A voice note or a photo with no caption gets one question. A
forwarded message is never acted on by itself: the reply lists how it was read and has a **Yes** button. Tapping it
(or replying `haan` to that message) runs it as if you had asked, under the same limits. In the terminal:

```text
/forward GS11500 pe 200 ka towel charge add karo
/yes
```

Where there is nothing to read the language from (a voice note, a bare photo, a message saved while the model is
down), the reply is in the language you last wrote in that chat; before you have written anything, English.

**When the model is down**, your message is saved and the agent says so. It is retried before anything newer and
every 60 seconds, and runs under the same rules on the booking as it is then. After 30 minutes a person gets it and
the agent never runs it. If you send "mat karo" or "cancel" meanwhile, none of your waiting messages runs. Saved
messages are lost if the bot restarts, because its mock database is rebuilt. While the model service hangs, the bot
can take about three minutes to move on from one call, and handles nothing else meanwhile.

**Editing a message the agent already acted on** changes nothing. If the edit raised a charge, the reply says
`If the total should be Rs 300, say so`; your `haan` then adds only the difference, within 30 minutes and only if
the bill has not changed meanwhile. If it lowered the charge, it points to `undo`.

Limits: the phrases are roman Hinglish only, and English staff must answer that question with `haan` or `nahi`
(no dev or regression case shows an English "yes", and every word the agent reads has to come from one).

## Teach it a room's name (v2)

Staff may call a room by a name the agent cannot know, such as "library". An approver can teach it. The example
uses the mock approver `a1` and room 204; `7` is the request number printed in the bot's log (`req #7`).

```sh
.venv/bin/python -m agent.lessons correct 7 --room-name library --room 204 --by a1
.venv/bin/python -m agent.lessons list
.venv/bin/python -m agent.lessons approve 1 --by a1      # used from the next message
.venv/bin/python -m agent.lessons rollback 1 --by a1     # not used from the next message
```

`approve` first replays the dev and regression cases with the lesson in place. It needs no key unless a case's
message uses the name; then it stops and names those cases, and `approve ... --live` asks the real model for their
answers (kept in `logs/gate/`).

`correct` reads the running Telegram bot's log; `--log FILE` names an earlier one (`logs/history/`). The console
chat keeps no log to correct, but it does use approved lessons. `correct` is refused unless something besides the
agent says the request went wrong, or it ended in a question or with a person. The name must be in that message,
and may not contain a word the agent already reads: "library" is accepted, "library room" is not. If the agent
cannot be sure which room a message means, it asks for the whole message again with the room number. The rules are
in [SPEC.md](SPEC.md), section 12a.

### Show the loop in Telegram

Needs `AGENT_VERSION=v2` and your own ID in `mock/staff.local.json` as an approver (`a1` in the example above).
If your entry there says `"role": "staff"`, `correct` answers "only an approver of H1 can do this" and your taps
on approval cards are refused too. Set the role to `approver` (and `hostel` to `*`), then restart the bot: it
reads that file when it starts.

1. Start the bot. If `python -m agent.lessons list` shows an **approved** or **proposed** lesson for `library`
   from before, roll it back or reject it first.
2. In the hostel group send `library room wale guest ka ID upload nahi ho raha`. The bot asks which booking. Press
   👎.
3. In a second terminal, show the failure in the report. The bot's log shows the request's number (`req #1`).

   ```sh
   .venv/bin/python -m eval.report weekly --log gostops-live.db
   ```

4. Correct it, using that number, then approve it with the lesson number that `correct` prints.

   ```sh
   .venv/bin/python -m agent.lessons correct 1 --room-name library --room 204 --by a1
   .venv/bin/python -m agent.lessons approve 1 --by a1
   ```

5. Send the same message again. The bot clears the upload for room 204 and says so, naming `GS11204`.
6. `.venv/bin/python -m agent.lessons rollback 1 --by a1`, send it once more, and the bot asks again.

You can send the same message a minute apart; there is nothing to wait for. To record it again, restart the bot,
so that the upload is stuck again. Lessons you rolled back do not get in the way.

## The weekly report

```sh
.venv/bin/python -m eval.report weekly --log gostops-live.db
```

Earlier runs of the bot are kept in `logs/history/`: name them after `--log` too, as many as you like. The Fix
column only knows the logs it is given, so the page lists any lesson that came from a log you left out.

One page on the last 7 days against the 7 before, the failures and what has been done about each, and the lessons
waiting for approval. `--out FILE` writes it to a file. It also marks, in each log, the changes that were undone or
reversed since.

### Alerts

```sh
.venv/bin/python -m eval.report alerts --log gostops-live.db
```

It prints what a developer should look at: a policy violation, too many changes gone wrong, an overdue card or a
failing tool. To have the Telegram bot post each new one, set `DEV_CHAT_ID` in `.env` to a developer chat's ID (not
the ops group) and add the bot to it. With it unset, nothing is posted. The rules are in [SPEC.md](SPEC.md),
section 12a.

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

## Logs

The bot prints what it is doing and saves the same lines to `logs/bot.log`. To watch from another terminal:

```sh
tail -f logs/bot.log
```

In the console chat, add `--logs` to print the lines (to stderr, not saved to a file).

One message, from arrival to reply (shortened):

```
gostops.agent: [u1] message from u1 (staff) in H1 (text): "Add Rs 200 towel charge to room 105"
gostops.model: model answered in 2.1s (1806 prompt, 295 completion tokens)
gostops.agent: [u1] req #1 understood: add_charge -> act (confidence 0.99) {"room": "105", "amount": 200, ...}
gostops.agent: req #1 tool find_booking ok in 0 ms {"room": "105"}
gostops.agent: req #1 tool add_charge ok in 0 ms {"booking_id": "GS11500", "amount": 200, ...}
gostops.agent: req #1 finished: decision=act outcome=resolved in 2133 ms
```

| To find | Search for |
|---|---|
| Everything about one message | its `[u…]` number, then the `req #` on its "understood" line |
| What was sent to a person | `card #` |
| Who pressed which button, and the result | `gostops.buttons` |
| Why a message got no reply | `ignored`, `not a request`, `already handled` |
| Model trouble: rate limits, repairs, outages | `gostops.model` |
| Anything wrong | `WARNING`, `ERROR` |

- **Hidden:** the bot token and model key, on every line, tracebacks included. In message text and tool
  details: email addresses, passport numbers, and numbers of nine digits or more (phones, ID numbers).
- **Not hidden:** guest names and the rest of the message text, cut at 200 characters. The startup line shows
  your group IDs. Treat the file as private; it is gitignored.
- The file is replaced at about 1 MB and the last 5 old ones are kept.
- The full record of each request, with tool results, is in the `requests` and `tool_calls` tables of
  `gostops-live.db`, which is rebuilt each time the bot starts. The log file stays.

### "Another copy of this bot is already running"

Telegram lets only one program at a time read a bot's messages, so run one copy.

- **Same machine:** a second copy stops at once with **"Another copy of this bot is already running on this
  machine"**, before it touches the running copy's database. Stop the first one, then start again.
- **Another machine with the same token:** Telegram answers with a `Conflict` error
  (`terminated by other getUpdates request`). A copy that receives it logs **"Another copy of this bot is
  already running with the same token"** and stops. In our test **both copies received it and both stopped**.
  This is deliberate: two live copies would each get a random share of the messages and answer from separate
  databases. Stop the other one, then start yours again.
