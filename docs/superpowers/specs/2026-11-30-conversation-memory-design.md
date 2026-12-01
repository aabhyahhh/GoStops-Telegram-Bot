# Design: conversation memory (v2, part 2)

30 Nov 2026. **Status: approved by the owner on 1 Dec, with the stricter rule for bare numbers (below).**

## Intent

Today every message is read on its own. The agent asks a question, staff answer, and nothing happens (seen in
the owner's live test: "room 102", then "GS11400"). This part joins an answer to its question, and lists the
choices when the agent knows them. 15 failing dev cases involve an answer or a dropped question: A5 A6 A10 C-O1
C11 C13 D-O1 D1 D3a D3b D7 D8 E-O1 G10b M-O1.

**Goal:** a short, clear answer completes the request, under the same rules as any other request.

**Not in this part:** follow-ups about changes already made (corrections, "still not working", chasers, repeated
messages: D5 D6 D9 F2 F5 F-O1 H5); any change to the model's instructions; memory across a restart.

**Failure, even if cases pass:** a change made on a guessed reading; an answer that gets round a rule; ordinary
chat taken as an answer.

**Constraints:** at most one model call per message; permissions stay in `agent/policy.py`; every word list names
the dev or regression case each word came from, and none comes from a held-out message; v0 and v1 behave exactly
as before and R0, R1 and R2 still replay byte for byte; the part is a switch, `memory`, in v2.

## Approaches

| | How a reply is understood | Gain | Cost |
|---|---|---|---|
| **A (chosen by the owner)** | Code reads the asked detail and runs the rules again | Predictable; replays saved answers | Unfamiliar wording is not understood |
| B | The model reads it with the question | More natural wording | New instructions and live answers; the model can misread |
| C | A first, then B | Both | Two paths to build and test, with B's risks |

## How it works

**What is remembered.** When the agent asks, the request's row keeps what was asked, the choices shown, and the
details already known (one new column, `pending`). An answer's row points to the question (`parent_id`, already
there). A question stays open for **30 minutes**.

**Is this message an answer?** In order:

1. A message with safety words is never read as an answer. It goes the normal way.
2. Only known staff of the same hostel can answer. Anyone else's reply leaves the question open (D3b).
3. Using Telegram's Reply on a question picks that question. Otherwise: the open questions this message can
   answer. One: it is the answer. More than one: ask which. None: the normal way, and the question stays open.
   One exception (SPEC section 8): a bare "haan" or "हाँ" while two or more questions are open gets "which
   one?", whatever those questions are (D8).
4. **The whole message must be the asked detail plus filler words.** Anything left over means it is not an
   answer. So "bed 7 pe" answers; "bed 7 pe, aur AC kharab hai" is handled as a new message.

| Asked | Accepted | Dev example |
|---|---|---|
| Which booking | A booking ID, room number or guest name; an ID wins | "room 101 wala, GS11303" |
| Which bed, which locker | A number | "sorry, bed 3 se" |
| How much | A number | "150" |
| Confirm an unusual amount | Yes, or the same number. Another number replaces the amount | "haan 20000 hi sahi hai" |
| What the charge is for | Up to 3 words besides filler, **and** the model must not call the message chat, a safety event or a complaint | "laundry ka" |
| What to do | An action word for that request (the D35 lists) | "reset kar do" |
| Which one (from a list) | The list number, a button, or a detail that fits exactly one choice | "GS11400" |
| Add the same charge again | Yes or no | |

**No model call** when code reads the whole message as an answer: there is nothing else in it to understand.
The charge reason is the one free text, so there the model's usual call is also made, as a check.

**After an answer**, the new detail is added to the earlier ones and the same rules run again, with **the person
who answered** as the one acting. So an answer can lead to a change, an approval card, a refusal or the next
question. A locker is still reset only if the question's or the answer's message asks for it.

**A bare number** [gate D36, the owner's rule] is a message that is nothing but a number, with at most "Rs" or
"rupees": "150", "2", "Rs 150". It answers a question only if it comes **from the person who asked**, or **from
anyone who uses Telegram's Reply** on that question (or taps its button). Replying never widens who may answer:
it is still only known staff of that hostel. A colleague's bare "150" typed normally is read as a new message.

**Language.** The reply to an answer is in the question's language, since "150" or "GS20418" shows none. An
answer written in Devanagari is replied to in Devanagari.

**Dropping and waiting.** A message that is only "cancel that request" (D7) drops the question and says so.
"GS11303 cancel kar do" names a booking, so it stays what it is today, a cancellation for a person (G4a).
"ek min" does nothing and leaves the question open (D2).

**No loops.** If an answer still does not settle it (the room has several guests), the agent asks once more, with
choices. If that fails too, the request goes to a person with both messages.

**Choices.** Shown when there are 2 to 4: bookings that fit ("1) GS11301 Rahul K. 2) ..."), changes that could be
undone ("1) Rs 100 soap, GS11500  2) Rs 150 towel, GS11400"), and free beds when the asked one is taken. On
Telegram each is also a button; typing the number works too. More than 4: ask for the booking ID. A button obeys
the same rules as a typed answer.

**Late answers.** After 30 minutes the question is closed and the message is read as new.

**Log.** One line says which question a message answered and what code read from it.

## What changes in the code

- `agent/memory.py` (new): open questions, and reading an answer. Kept out of `core.py`, which is already large.
- `core.py` looks for an answer before the model; `gate.py` runs the combined request; `db.py` gains `pending`.
- `replies.py` lists choices; `buttons.py` and `bot.py` add choice buttons. For Telegram's Reply, sending a
  message has to report its message ID.

## How it is checked

- Tests first, each seen to fail. Regression cases first too, for the owner to review: "no" to a repeat charge
  (no dev case has a "no"); "good morning" while a reason is asked; an answer after 31 minutes; a complete new
  request while a question is open.
- v2 over the dev set on saved answers: no case newly fails, safety counts stay 0, and with `--without memory`
  the fixed cases fail again. The fuzz test gains replies, button choices and several open questions.
- 15 is the most this can fix, not a forecast. In one repeat each, C-O1 and M-O1 go to a person without asking.

## Risks

- The word lists come from a small set of dev replies, so unseen wording will work less often than on dev cases.
  It then does nothing risky, but staff must say it another way.
- Any staff member of the hostel may answer (SPEC section 8). With D36 a colleague's bare number no longer
  answers unless it is a Reply. What remains: the asker's own bare number typed for another purpose, within 30
  minutes, would be taken as the answer; a charge up to Rs 500 could then be added, with Undo.

## Order of work

1. Open questions, and "which booking" answers. 2. The other answers, drop and wait. 3. Choices and buttons.
4. Two open questions, late answers, no loops. Each step is committed with its case IDs.

## Left to the builder

Reply wording in the three languages, the shape of `pending`, and log wording.
