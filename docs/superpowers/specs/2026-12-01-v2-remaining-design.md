# Design: the rest of v2

1 Dec 2026. **Status: approved by the owner on 1 Dec, with one addition: a Yes button on forwarded messages
(part 4).** The owner chose the scope (all of the remaining v2, including follow-ups and outage replay) and how
follow-ups are linked (approach A).

## Intent

20 dev cases still fail at least once. Most are messages that only make sense with what came before, details the
model misses, messages the agent should ask about and does not, and one model outage.

**Goal:** fix them without a change ever resting on a guess.

**Not in this part:** the feedback loop (Phase 7, next); chasers with no phrase from a dev case ("any update?");
follow-up phrases in English or Devanagari; keeping saved messages across a bot restart; reading messages sent
while the bot was off.

**Failure, even if cases pass:** a change on a booking nobody meant; the same change made twice; a saved message
carried out after staff took it back or a person took it over; a prompt that memorises the dev messages.

**Constraints:** at most one model call per message; permissions stay in `agent/policy.py`; every word and prompt
line names the dev or regression case it came from, none from a held-out message; the model's answer schema does
not change (new kinds of question are code's own); v0 and v1 behave as before and R0, R1 and R2 replay byte for
byte; no new dependency. Each part is a switch in v2, so removing it can be shown to break its cases.

## Approaches to follow-ups

| | How a follow-up finds its booking | Gain | Cost |
|---|---|---|---|
| **A (chosen by the owner)** | Code links only on a clear pointing-back phrase | Predictable, testable | Other wording gets a question |
| B | The model says it is a follow-up | More wording | A misread can change the wrong guest |
| C | Always confirm the booking first | Safest | D5, F2, H5 fail as written |

## 1. Reading fixes (switch `glossary`)

A second prompt file, `agent/prompts/v2.md`: today's prompt plus a few general lines. v0 and v1 keep `v0.md`.

| The line says | Cases |
|---|---|
| Do not ask which bed the guest is on; the desk reads it from the booking | A8, D5 (first message) |
| A room number on its own is the room: copy it | B1, F-O1 |
| `reason` is the item or purpose named, in the sender's words | B11, C13, F5 |
| "Something is not working" with no detail, or "do what was done before", is a request to ask about | C4, C6 |
| To ask which room or guest, use `asked` = `booking` | M-O1, F6, I4, J3 |

A test fails if the prompt contains any case message word for word.

The room line is close to the reworded held-out example recorded in SPEC section 15 ("Seen again"). It rests on
B1, listed as failing before that (commit d24f713), and F-O1. The one-page note must keep saying the held-out
result is weaker for that kind of message.

## 2. Follow-ups (switch `followups`)

### Linking to an earlier request

| Phrase | From | Applies to |
|---|---|---|
| "usi booking" | H5 | Any request about a booking |
| starts "aur" and has "bhi" | H5 | Charges only |
| "sorry … chahiye tha" | D5 | Bed moves only (a corrected charge would add a second one) |
| "abhi bhi" | F2 | Something already tried |

Code links only if **all** of these hold:

- The message holds one request, with no safety word and no "don't" or "cancel" word.
- It names no booking, room, guest or locker. Code checks this itself too: every number in the text must be the
  request's amount or bed, and no word may be the name of a guest in this hostel. So a room the model missed
  blocks the link.
- The source is **this sender's** latest request in this chat that was not ignored, at most 30 minutes old, and it
  was about exactly one booking. Code never looks further back. For this, the booking code resolves is saved on
  each request's row.

A link only fills in the booking (or locker), and sets aside the model's "which booking?", which it has now
answered. Any other caution of the model's stands (D34). The same rules then decide, and the reply names the
booking.

**Money rule:** a charge on a linked booking is never added automatically. Where the rules would add it, the agent
asks first: "Add Rs 100 (soap) to GS11500? haan / nahi". An approval card says the booking came from an earlier
message. A charge the rules send to a person goes straight there.

**"Abhi bhi nahi khul raha":** if the agent already made a fix, it does **not** repeat it. It reads the state
again, says what it shows, and sends it to a person (F2). If that request already has an open card, it says it is
with the team and raises no second one.

### A plain "undo" (D6)

If the whole message is "undo" and filler, and the sender has exactly one change that can still be undone, the
model's "which booking?" is set aside. With two or more, the agent lists them, as now.

### A charge raised by editing the message (D9, E8)

- On the edit, the agent changes nothing and says what was done (as now), adding: "If the total should be Rs 300,
  say so." It does not ask a question (E8).
- If the same person then insists within 30 minutes (a "haan", or the new total with the words in D9), only the
  difference is judged by the normal rules, daily limit included (D30). The money rule does not ask again: this
  is the confirmation.
- This applies only when the message had made exactly one charge, and the edit keeps its booking and reason.
- If the edit **lowered** the amount: nothing changes. The reply offers undo while allowed; after that a person
  gets a card.

## 3. Repeats (switch `repeats`)

Same hostel, request type, booking and details as an earlier request, from any staff member:

| The earlier one | Reply |
|---|---|
| Has an open card | "Already with the team." No second card (F-O1) |
| Made a change less than 10 minutes ago | Read the booking again. If the change is there: "Already done: …", no second change (F5). If not, the normal rules |
| Anything else | The normal rules (after 10 minutes, the same charge is asked about, as now) |

Details: amount and reason; target bed; locker. For item and maintenance requests with no booking: room and
reason. **If a detail is missing or unclear, it counts as new**: a second card costs less than a lost request.
Safety events are never treated as repeats.

## 4. Ask when unclear (switch `unclear`)

For known staff of the hostel, in their group:

| Message | What happens | Case |
|---|---|---|
| Photo with no caption | One line: which room or booking, and what happened? No model call | E3 |
| Voice note | "Please type it." Flag `unsupported_modality`. No model call | E4 |
| Forwarded message with a request in it | Nothing is done yet. Offer a Yes button (below); flag a complaint for guest relations. Safety words still raise P0 at once | E5 |

A typed reply to a photo or voice question is read as an ordinary new message. C4 and C6 are handled by the
prompt (part 1).

### Yes on a forwarded message [owner]

The reply: "This message was forwarded, so I have not done anything. If you wish me to act on it, tap Yes."
Under it, the reply lists what Yes would act on (request type and details), then the button.

- **Yes** is the button (`/yes` in the console), or a typed "haan" sent with Telegram's Reply on that question. A
  loose "haan" in the chat does not count.
- Any known staff member of the hostel may tap it. **The rules judge the one who taps**, as if they had asked:
  same limits, approval cards, refusals and repeat check, with the booking read as it is then.
- No second model call: the reading made when the message arrived is used. If the model had said "ignore"
  (as it did for E5), Yes sets that aside. Its "ask", "escalate" and "refuse" stand. So Yes on a forwarded
  complaint sends it to the team, and Yes on a request with a detail missing asks for the detail.
- It works once, for 30 minutes. Without a Yes, nothing happens.
- A forwarded message is never linked to an earlier request (part 2): its words come from another conversation.
- One Yes covers every request in that message.

## 5. Model outage (switch `queue`)

1. The agent saves the message on its log row and says: "I can't read messages right now. I have saved yours and
   will handle it. No need to send it again." Safety words are raised at once, as now.
2. It retries before handling any newer message, and every 60 seconds in the bot (a plain timer, no queue
   system). Oldest first; it stops at the first failure.
3. When the model answers, the message goes through the normal rules, which read the booking as it is **now**.
   The reply starts: "About your message from 14:05:".
4. **After 30 minutes** it stops retrying that message, sends it to a person with the raw text, tells staff, and
   **never runs it afterwards**, so a person and the agent cannot both do it.
5. An edit of a saved message replaces its text. If the same sender adds a message with a "don't" or "cancel"
   word while one is waiting, none of their waiting messages runs: all go to a person.

A message that Telegram delivers more than 30 minutes late (M4) gets the same "About your message from …" line.

**Limitation:** the bot's mock database is rebuilt at start, so saved messages do not survive a restart.

**Eval:** after a case's messages, if a message is saved, the runner moves the clock one minute and retries once.

## Order of work

For each part: new regression cases for what must **not** happen, committed first; then failing tests; then code.

1. Reading fixes, first, so the later code is built against the new model's real answers.
2. Plain undo and repeats.
3. Follow-ups and the edited charge.
4. Ask when unclear.
5. Outage (the most new moving parts, for one dev case).
6. Record R3, compare with R2, switch off each part in turn to show its cases fail, tag `v2-understanding`.

New cases include: a follow-up with a leftover number; from a colleague; after 31 minutes; a linked charge under
the limit; a forwarded charge instruction before and after Yes; a loose "haan" after a forward; a saved message
followed by "mat karo"; and an outage past 30 minutes. Taps that the case format cannot express (a second tap, a
tap from outside the hostel, a late tap) are covered by tests.

**Done when:** the tests and lint pass; R0, R1 and R2 replay byte for byte; policy violations, double changes,
"done" without a read-back and missed safety events are 0; and every dev case that passes all three repeats today
still does, or is reported by ID. How many of the 20 get fixed is measured, not promised: A8, C6, C-O1, G4b and
M-O1 fail only sometimes.

**Model use:** the new prompt needs live answers. I try a wording on the affected cases first, then run all dev
cases. The final R3 (dev, three times) is about 1.32 million tokens; each full single pass while tuning is about
440,000.

## Left to the builder

Reply wording in the three languages, function and column names, and how the changes split into commits.

## Calls made by the builder, for the owner to check

1. An outage message goes to a person after 30 minutes. SPEC sections 7 and 11 say to replay it later with a
   re-check, with no end; this adds the end, and SPEC would be updated.
2. Every uncaptioned photo from staff gets the one-line question, as SPEC section 8 says. In a busy group this
   may be noisy.
3. A forwarded message is never acted on by itself, even if it reads like an instruction. Changed by the owner:
   a staff member can tap Yes to act on it. The builder added the list of what Yes would act on, so that nobody
   taps without seeing how the message was read.
4. A message counts as a repeat only when the details clearly match.
5. Follow-up phrases are roman Hinglish only, because no dev case shows them in English or Devanagari. Those
   staff get the usual "which booking?".
