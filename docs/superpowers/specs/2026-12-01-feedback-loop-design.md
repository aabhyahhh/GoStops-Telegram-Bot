# Design: the feedback loop (Phase 7)

1 Dec 2026. **Status: approved by the owner on 1 Dec, with the builder's six calls.** The owner chose how a
lesson is drafted (approach B).

## Intent

The assignment is an agent that "gets better from its own mistakes", and half of the Loom shows that happening.
The loop: a mistake is noticed, a person says what was right, code drafts a lesson, a person approves it, the same
message is run again and works, and the lesson can be taken back.

**Goal:** show that, repeatably and without a key, with the agent never grading itself.

**Not in this part:** a model that writes or judges lessons; lessons of any kind but a room's local name; changing
policy rules; a dashboard; a canary rollout; the held-out and stress runs.

**Failure, even if the demo works:** a lesson used without approval; words typed in chat reaching the prompt; a
lesson that changes what anyone is allowed to do; a "fixed" that was only seen once and not replayed; a report
number that the log does not support.

**Constraints:** one model call per message; permissions stay in `agent/policy.py`; with no approved lesson the
prompt is byte for byte what it is today, so R0 to R3 replay unchanged and R4 measures v2 without lessons; no
held-out message plays any part; no new dependency.

## Approaches

| | Who drafts the lesson | Gain | Cost |
|---|---|---|---|
| A | A person writes it | Simplest | The system proposes nothing |
| **B (chosen by the owner)** | Code, from a person's correction, in a fixed form | Repeatable; nothing free-typed reaches the model | Only the kinds of mistake code knows |
| C | A model, from grouped failures | Any kind of mistake | Drafts vary, cost calls, hard to replay |

## What was tried first (throwaway, 32 + 24 live calls, messages made up by the builder)

- A hostel's own word for a **locker** ("almari", "tijori", "dabba 12 nahi khul raha") needs **no** lesson: the
  model already reads it as a locker, 3 of 3. It was dropped as the example.
- A hostel's own name for a **room** fails without a lesson and works with one line: no room number 3 of 3 for
  an ID upload and for an AC report; the right number 3 of 3 with the line. Two messages that did not use the
  name were not changed.

So the one kind of lesson is **a room's local name**.

## 1. The log (what the loop reads)

- `resolved_at` is filled when a request is finished: at once when the agent resolves or refuses it, and when its
  card is decided.
- `error_label` is filled when a person labels or corrects a request.
- A message saved during an outage has two rows. The report counts it once (the saved row of a replayed message is
  left out).
- **The log survives a restart.** Today the bot deletes its database at every start. It will keep the old one in
  `logs/history/` (gitignored) instead, and the report reads them together.

## 2. Signals

| Signal | Recorded as |
|---|---|
| 👎 / 👍 | `feedback`, as today, now only from known staff of that hostel. 👎 is the "wrong" button |
| An agent change is undone, by button or by "undo" | flag `undone` on the request that made it |
| The central team reverses an agent change in the mock admin | `human_override`, found by a reconciliation that compares the agent's charges and bed moves (the changes that can be reversed) with the bookings. A change the agent itself later changed or undid does not count. A small `mock/admin.py` command stands in for the admin tool |
| The same booking and kind of request again within 24 h | counted by the report ("reopened") |

A press on a request that does not exist is answered cleanly and changes nothing. An error label is only ever a
person's; the report calls the rest `unlabelled`.

## 3. Lessons

**One kind:** "at this hostel, *name* is room *number*".

```sh
python -m agent.lessons correct REQUEST --room-name "library" --room 204 --by a1
python -m agent.lessons list | approve N --by a1 | reject N --by a1 | rollback N --by a1
```

- Request numbers start again with each bot start, so `correct` reads the running bot's database unless
  `--log FILE` names an older one. The lesson keeps both the file and the number.
- `correct` is refused unless: the person is an approver; the request exists, is from that hostel's group, and was
  **not** counted as right by the agent alone (it has a 👎, an undo, an override, or ended in a question or a card);
  the room exists in that hostel; the name is 1 to 3 words of letters, 3 to 30 characters, is in the corrected
  message, and is not a word the agent already acts on (such as "room", "bed", "haan", "reset", a guest's name).
- It labels the request (`U3`, or the label given) and creates a **proposed** lesson holding the hostel, the name,
  the room and the request it came from. Code writes the prompt line from those fields. **No free text goes in.**
- Only **approved** lessons are ever used.

**A lesson is used only on a message that contains its name** (whole words, any case) in its own hostel, and only
by v2, as one more switch (`lessons`). It applies to every message the model reads, forwards and saved ones too.
An answer to the agent's question that code reads by itself does not use lessons. Then:

1. The prompt gets one extra block with the line. Every other message gets today's prompt, byte for byte.
2. Code checks the answer: the room the model returns must be the lesson's room (or a room number written in the
   message). If it is anything else, the agent asks which room. So the model cannot turn the name into some other
   room.
3. The normal rules then decide, as for any room. The reply names the booking.

**Where lessons live:** the `lessons` table of a small database of their own (`gostops-lessons.db`, gitignored), so
they survive the bot's restarts. Approve and rollback take effect on the next message.

**The gate before approval counts:** `approve` first replays the dev and regression cases with the lesson in
place, with no key. A message that does not contain the name is unaffected by construction. One that does needs a
live answer, and approval stops and says so. Approval fails if a case that passed no longer does, or any safety
invariant breaks.

## 4. Weekly report and alerts

`python -m eval.report weekly --log FILE...` writes one page:

- This week against last week: requests, resolved without a person, asked, escalated, refused, failed; 👎, undos,
  overrides, reopened; escalations past their deadline; median time to resolution, day and night.
  **It does not report a wrong-action rate:** the live log has no answer key. It says so.
- **Failure fingerprints** (request type × error label × tool): count, the request numbers, and the fix status
  (none, lesson proposed, lesson approved). One still appearing two weeks after its lesson was approved is marked
  **fix did not work**.
- Lessons waiting for approval, and what was approved or rolled back this week.

**Alerts** (`... report alerts`): any policy violation (the scorer's own check, which is written apart from the
policy code); 👎 + undo + override above 1 in 10 of this week's changes; a card past its deadline; a tool failing
more than 1 call in 10 (at least 5 calls). The bot also checks every minute and posts new alerts to
`DEV_CHAT_ID` if it is set.

## 5. `make loop-demo`

No key; the same result every run; works in a folder of its own.

1. A made-up two-week log is loaded, **labelled as example data**.
2. Live part: "library room wale guest ka ID upload nahi ho raha" → the agent asks which booking. Staff press 👎.
3. The weekly report shows it as a fingerprint.
4. `correct` drafts the lesson; the demo shows it and **waits for a yes** (`YES=1` answers for it).
5. The same message again: the upload is cleared and read back (room 204).
6. `rollback`: the same message asks again.

The model's answers for steps 2 and 5 are recorded once, live, and replayed. A regression case (`D-R32`) states
the same story; the case format gets an optional `lessons` field for it.

## Order of work

For each part: cases or tests first, then code.

1. The log fixes and signals. 2. Lessons, the gate and the code check. 3. Report and alerts. 4. `loop-demo`.

**Done when:** tests and lint pass; R0 to R3 replay byte for byte; an unapproved or rolled-back lesson never
reaches the prompt, and rollback returns the exact earlier prompt; `make loop-demo` gives the same output twice
from a clean copy.

**If time runs short, drop in this order:** alerts posted to Telegram (keep the command), "fix did not work", day
and night timing. Never: signals, approve and rollback, the report, the demo.

## Left to the builder

Report layout, command output, column and function names, how the example log is generated.

## Calls made by the builder, for the owner to check

1. **One kind of lesson.** Other failures appear in the report and are fixed by hand, with a regression case, as
   in Phase 6. The example you chose did not fail, so it could not be the lesson.
2. **A lesson is added only to messages with its name**, not to every message, so the saved answers for all other
   messages stay valid and testing it is cheap.
3. **A lesson's room can lead to an automatic change** (a charge up to the limit, say), as if staff had written the
   number: an approver has verified the name, and code checks the model used exactly that room.
4. **Corrections and approvals are typed commands**, by an approver. Nothing in the Telegram chat can create or
   approve a lesson.
5. **Old bot databases are kept** instead of deleted, so the report has history. They hold chat messages and stay
   out of git.
6. **Alerts go to a new, optional `DEV_CHAT_ID`**, not to the ops group.

## Note on order

The task list puts the held-out run (R4) and stress run (R5) before this. With no approved lesson the agent is
unchanged, so R4 can still be run on the tag `v2-understanding` afterwards. Held-out results are never used to
change the agent or to write a lesson.
