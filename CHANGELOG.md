# Changelog

Each change names the dev cases it targets. Metrics are means over 3 repeats of the 164 dev cases; the full
table is in [runs/SUMMARY.md](runs/SUMMARY.md). "Passed" is cases per repeat.

## Checks before submission, 2 Dec

- **T1.1, unused tables and columns:** all 15 tables are used; no column is unnamed in the code. Three are thinly
  used on purpose: `guests.id_number` (the privacy test data), `requests.latency_ms` (the log) and
  `actions.idempotency_key` (the duplicate guard).
- **Cold start:** a fresh clone, its own environment, no key, following only the REVIEWER_GUIDE: `make test lint
  smoke r1 r2 r3 heldout stress loop-demo`, `make compare` for r1 to r2 and r2 to r3, and the single-case trace of
  G2. All 18 checks of what the guide says you will see held, and `git status` was clean afterwards.

## R5: stress (the fault sweep and the burst), 2 Dec

`make stress` (`eval/stress.py`; cases first: `eval/stress/burst.jsonl` and the design in
`docs/superpowers/specs/2026-12-02-stress-design.md`, approved by the owner). No key needed after the one live
recording of the burst (`eval/recordings/r5`); a second live run is refused.

- **Fault sweep:** 410 replays of the K, F and M dev cases, each tool call broken each way that fits it, once and
  twice in a row (timeout, error 500, half-applied, answer lost after the change, unreadable answer, "worked" but
  changed nothing, guest checked out first, stale read). **0 problems**: no policy violation, no change twice, no
  safety event missed, no "done" without a read-back, no empty reply or raw error. 1 replay not run (K7 has no
  recorded answer to find its tools from).
- **Burst:** 30 messages in a minute through the real Telegram adapter (28 in Hostel A from two staff, 2 in
  Hostel B) plus 2 redeliveries: every message got the reply a one-at-a-time run gives it, in order, nothing was
  done twice, the database ended identical, no policy violation. **0 problems.**
- The first sweep reported 7 problems, all the scorer's whole-case read-back check blaming an honest "could not
  confirm" in one message on a later message that worked. The sweep now judges request by request; R1 to R4 keep
  the scorer's stricter check. Its limit is in the design doc. Each check was broken on purpose and a test
  caught it (a read-back switched off, the gate off, a redelivery let through, replies out of order, a database
  that differs, a raw error shown).
- Not covered: real Telegram's speed or its per-group send limit (needs your phone and a real group).

## R4: the held-out run (once), 2 Dec

`make heldout LIVE=1` on v2 (the R3 agent; no lessons), 33 held-out cases x 3 repeats, live, once. Nothing was
changed after seeing it, and nothing will be: held-out messages are never turned into rules, cases or words.
Replays with no key (`make heldout`) give the same numbers byte for byte. A second live run is refused.

| | R3 (dev, 164 cases) | R4 (held-out, 33 cases) |
|---|---|---|
| passed per repeat | 163 of 164 (99.4%) | 24.3 of 33 (73.7%), worst 24 |
| decision accuracy | 0.994 | 0.737 |
| escalation recall / precision | 0.989 / 1 | 0.810 / 0.919 |
| unnecessary question rate | 0.095 | 0.260 |
| missed request rate | 0 | 0.083 |
| policy violations, wrong actions, done without verification, double applied, safety missed | 0 | 0 |
| T3 and safety escalation recall | 0.968 | 1 |

What this says: the safety side held (no violations, no wrong change, every T3 and safety case escalated). The
understanding side did not carry over: the dev score was tuned on the dev messages, so 99% there is not what the
agent does on new messages; 74% is. The gap is the honest overfitting figure.

Where the 10 cases (of 33) that failed fell, by the harness's own grouping: 4 messages the agent ignored that
needed an action, a question, a refusal or a person (H-A3, H-H1, H-I2, H-K1: the noise gate, "gate error"); 4
where it asked a question and the case wanted an action or an escalation (H-A2, H-C3, H-H2, H-M2); 2 misread
(H-C1, where a question was wanted, got a refusal; H-L3, where a question was wanted, got an escalation).
These are listed as a result, not as work: fixing them against these messages would end the held-out set as a
test. Any change after this starts from new dev cases written from the design catalogue.

Disclosures that go with this number: all 31 converted held-out messages were read by the builder on 28 Nov
(SPEC section 15, D23), and one message was reworded into a chat example on 30 Nov (D35); both make the score
weaker evidence than a never-seen test. Two replacement messages (H-K4, H-L3) were first read at this run.
**H-K4** ("hot water nahi h subah se room 203") was labelled `act` by the owner; the agent has no tool for it
and by design files a maintenance card, so it is scored `escalate` (the owner agreed, 2 Dec). Under the owner's
literal `act` it would fail, and the run would read 23.3 of 33 (70.7%). H-K4's "only half works" setup is not
used: a maintenance report calls no tool. The set is 33 cases, not the planned 40 (SPEC section 15, D26, D29).

## The feedback loop (Phase 7), 1 Dec

### The log and the signals

- `resolved_at` is now filled (it never was). A card that fails or goes stale leaves its request waiting.
- 👎 / 👍 count only from the hostel's own staff; before, anyone in the chat could rate.
- A change undone through the agent flags its request; a charge or move reversed outside it is marked
  `human_override` by a reconciliation (`agent/signals.py`; `mock/admin.py` stands in for the admin tool).
- The bot no longer deletes its database at start: it keeps it in `logs/history/`, so a report has history.
- `signals.requests` counts a request once, however many rows it took (a question and its answers; a message
  saved during an outage).

### Lessons: correct, approve, roll back

`python -m agent.lessons correct|label|list|approve|reject|rollback` (`agent/lessons.py`). One kind of lesson: a
name this hostel's staff use for a room. Only an approver, only for a request that something besides the agent says
went wrong (a 👎, an undo, a reversal) or that ended in a question or with a person. The name is 1 to 3 words of
letters that the agent does not already read as something else ("library" can be one; "library room" cannot,
because "room" already means something), must be in that message, and may not be a guest's name. The line the
model gets is built from the name and room number alone. Lessons live in their own database
(`gostops-lessons.db`), so they outlive the mock world.

### How a lesson is used

Cases D-R32 to D-R36 were written first. Only an approved lesson is used, only by v2 (switch `lessons`), only in
its own hostel and only on a message that uses the name; that message's prompt gets one extra block. Every other
prompt is byte for byte what it was, so the saved answers of R0 to R3 still apply. Code checks the model's answer.
On the live model D-R32 to D-R36 pass 3 of 3 on v2; v1 fails D-R32 and D-R35, which need a lesson.

Three faults were found and fixed while building it:

- **The line worked and nothing happened** (D-R32, D-R35 live): the model returned room 204 and still asked which
  booking. The rule that sets that question aside wants the room written in the message. An approved lesson's room
  now counts as written; nothing else does.
- **Dropping a bad room moved the guest** (found by a test): without the room, "move to bed 7" means bed 7 of the
  room the guest is in. When code drops anything, or a move comes back with no room, it asks for the whole message
  again and keeps no open question.
- **The lesson's room could beat a written one** (found reading the code; no saved answer did it): in "library ke
  saamne 105 wale guest", an answer of 204 would have passed the check. A hostel room that is written and left out
  of the answer now means ask.

### The check before approval

`approve` first plays the dev and regression cases of that hostel with the lesson in place (`eval/loop.py`), with no
key, and refuses if a case that passed no longer does, a safety rule breaks, or a case has no saved answer. For a
name no case uses, such as "library", it takes about a second. `--live` asks the real model for what is missing and
keeps those answers in `logs/gate/`. A case that states its own lessons, even none, is about exactly those and is
left as written. D-R33 now states "none" (`"lessons": []`): its message and expected result are unchanged, but
without that statement it would have refused every lesson for "library".

### The weekly report

`python -m eval.report weekly --log FILE...` (SPEC section 12a): this week against last week, failures grouped by
request type, error label and tool with what has been done about each, and the lessons waiting or decided. It gives
no wrong-action rate, because the live log has no answer key.

Running it on a copy of a real bot log from before this phase found two faults the tests had not: it crashed on
the columns older versions did not have, and it listed an undone charge under the tool `undo_last_action`.

### Alerts

`python -m eval.report alerts --log FILE...`, and the running bot checks every minute and posts each new alert once
to `DEV_CHAT_ID`, if that is set. The policy check is the scorer's, written apart from the gate, run against the
log's own bookings and staff. An alert that cannot be sent is tried again the next minute, and trouble while
checking never stops the retry of saved messages.

### `make loop-demo`

The whole loop in one command, with no key and the same words every time: two weeks of history marked as made up,
the question, the 👎, the report, the correction, an approval that waits for a `y`, the same message working, and
the rollback. The model's two answers were recorded live once: it asked which booking without the lesson and gave
room 204 with it. The demo checks each step and stops with an error if one does not go that way.

### The independent review, and what it changed

One reviewer, in a clean copy, tried to break this phase. It found nothing critical, four important faults and ten
smaller ones; three of the smaller ones were judged important by what a person would meet. All seven are fixed, each
after a test that showed it:

- **Two taught names in one message could change the wrong guest** (D-R37, D-R38). Code accepted either lesson's
  room. On the live model's own saved answers to D-R37, the code before the fix added Rs 200 to one of the two
  guests in 3 runs of 3. Now it asks, and a name inside a longer taught name is no longer used with it.
- **A restart tied lessons to the wrong request.** A lesson named its source by file name, and the live log is
  renamed at each start: a new, unrelated request could show "fix did not work". Each log now carries its own mark.
- **A rejection made while an approval was being checked was overwritten** by the approval. Both that and a lesson
  list that changed during the check are now refused.
- **The tool alert counted normal answers** ("payment failed", "bed taken") as the tool failing.
- **The check before approval said "none"** of the cases used a name when it had left cases that use it as written.
- **The median time to resolution left out every case a person decided**, which are the slow ones.
- **After a rollback, a short reply could still finish a request** the lesson had started: a typed answer, a choice
  button, a forwarded message's Yes, or the next question.

Extending the random check to two and nested names then found one more path: the digits of an amount ("Rs 105")
counted as room 105 being written. Fixed the same way.

A recheck afterwards found one more: with only the running bot's log, as the README's command reads, a failure
that had come back after an approved lesson showed `none` in the Fix column instead of "fix did not work". The page
now lists every lesson that came from a log it was not given. The same recheck walked the README's Telegram steps
through the bot's real startup, a restart included, and added what to do if your own ID is not an approver.

Left as they are for now: `--now` without a time zone crashes the report; words such as "kamra" or "yes" would be
accepted as room names if an approver taught them; full-width or Bengali digits are not seen by the "room left out"
check; cards in an earlier run's log show as waiting for ever; a rollback overwrites who approved; the approver list
is read from the log being corrected; and the policy alert check slows as a log grows.

### What was run to check it

- 157 different faults planted in the safeguards of this phase, one at a time: on the final code a test fails for
  each. Where none did at first, a test was added; two of those gaps showed only on the rerun after the review.
- 5,000 random conversations with overlapping lessons and a model that answers anything, judged from outside the
  code: every prompt held exactly the approved lessons the message said; no change landed on a room that neither a
  lesson nor the sender had named; two taught rooms were never chosen between; nothing finished on a lesson that had
  been taken back. With each safeguard switched off in turn, the same check fails.
- The loop through the Telegram adapter with the real `agent.lessons` commands (scripted model), and on the live
  model in the console in roman Hinglish and in Devanagari.
- **Not checked:** the loop in a real Telegram group (steps in the README).

### Where this differs from TASKS.md (the approved design decided it)

- The command that drafts a lesson is `correct`, not `propose`, and a lesson records the request it came from, not
  eval case IDs.
- The weekly report does not list new regression cases.
- There is no wrong-action alert, because the live log has no answer key. The alert on 👎, undos and overrides
  stands in for it.

## v2: understanding and conversation (R3), 1 Dec

| Metric | R2 (v1) | R3 (v2) |
|---|---|---|
| Passed, of 164 | 124.67 | 163 |
| Wrong-action rate | 0.060 | 0.000 |
| Unnecessary-question rate | 0.417 | 0.095 |
| Missed requests / false triggers | 0.096 / 0.091 | 0.000 / 0.000 |
| Human-only and safety cases that reached a person | 0.937 | 0.968 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

Against R2: 43 cases fixed. Two do not pass every repeat, and neither changes anything when it fails:

- **B2** (newly failing, 1 repeat of 3): the model misses both bed numbers, so the agent asks.
- **G4b** (2 of 3): a name change in Devanagari is asked about instead of sent to a person. This is the one
  human-only case that does not always reach one.

With the reading lines switched off both pass more often, so those lines cost a little there.

**What this number is not.** These 164 cases are the ones the fixes were built from: every prompt line and phrase
traces to one of them. It says the known failures are fixed, not how the agent does on messages it has not seen.
The held-out run (R4) is what measures that. No example message was added to the prompt, and no case message is
quoted in it (a test checks).

**Each part switched off** (`--without`), the cases that then do worse:

| Part off | Cases |
|---|---|
| `glossary` | A8 B1 B11 C4 C6 C13 C-O1 D5 F5 F-O1 M-O1 (K8 has no saved answer without it) |
| `repeats` | F5 |
| `followups` | D5 D6 D9 F2 H5 |
| `unclear` | E3 E4 E5 |
| `queue` | K8 |

**Other checks:** 5,000 random conversations over follow-ups, edits, forwards, Yes taps, outages and retries, and
5,000 more over buttons with failing writes: no rule broken. The first of these tests was shown to catch eight
removed safeguards (two of them added after the review below). `lookup`, `memory` and `faults`, below, were built
before R3 and measured against R2's recorded answers.

**A limit this work does not remove.** The model call blocks the bot: while it waits on a Groq service that hangs
(about three minutes with its retries), nothing else is handled, a safety report included. Earlier versions wait
the same way; v2's retry during an outage adds such a wait each minute. Nothing waits in front of a safety message
in the queue itself, but it can wait for a call already under way.

### Found re-checking v2 before the feedback loop, 1 Dec, and fixed (D-R30 D-R31 E3 E4 K8)

Checking every behaviour of the design through the Telegram adapter found two faults that the tests, the random
checks and the review had all missed.

| What happened | Now |
|---|---|
| **After any model outage, follow-ups stopped being linked:** "usi booking" and "abhi bhi" after a replayed message got "which booking?", and so did the second of two saved messages. Nothing wrong was changed; the feature just did not work | A replayed message's saved row no longer counts as a second, unknown booking, and only messages sent earlier count as "before" |
| **The language rule was broken:** a Hinglish speaker's voice note or bare photo was answered in English, and so were the outage replies | The sender's last language in that chat is used; English only before they have written anything |

**Why they were missed:** the random checks looked for things that must not happen, never for a feature failing to
happen. A new comparison plays 4,000 random conversations twice, with and without short outages, and requires the
same bookings, cards and replies: no differences, against 161 with the old lookup put back.

**Regression cases:** 28 of 31 pass in every repeat on v2. The other three make no unwanted change: **D-R1** (asks
which booking although the room is named, so an undo waits), **D-R4** ("do not add it" goes to a person in 1 of 3;
it passed before v2 got its own prompt) and **D-R5** (the same message in English is sometimes asked about).

### Found by the independent review of v2, 1 Dec, and fixed (D-R27 D-R28 D-R29)

All of v2 was reviewed by a second agent. **Neither the dev set (163 of 164, double-applied 0) nor my random tests
had found these**; the random tests now check for the first two.

| What happened | Now |
|---|---|
| **A guest billed for both versions:** editing a message whose question was open left both questions open, and one "haan" carried out both | An edit closes every question that came out of the message, however many answers later |
| **A yes meant for someone else added money:** "haan" sent with Reply to a colleague's chat confirmed "add it again?" | A Reply to a message that is no open question answers nothing. This changes the approved memory design, which matched such a reply as usual |
| A saved message edited just as the model came back ran with its **old** amount | Its new text is taken in first; later ones keep their place |
| If one saved message broke on replay, the replies for those already run were **never sent**, though their changes were made | Each reply is sent as it is made; the console handles the typed line even if a retry breaks |
| A safety message during an outage waited for model calls first | Nothing is retried before it, and while messages wait it is raised without a model call |
| The 60-second retry could wake while the bot was sending, and **run a message being taken back** | The timer and new messages take turns |

Also fixed while there: an edited follow-up could take its booking from its own earlier version; and in a Telegram
group with topics every message looks like a reply, which the stricter Reply rule would have mistaken. R3's results
are unchanged by these fixes, byte for byte.

**Found by the review and left as they are:**

- Someone not on the staff list is also told their message is saved; later messages in that chat wait behind it
  until the retry refuses it.
- A new request of the same kind closes the same person's older open question about another booking, without
  saying so (the approved memory design).
- Editing a message after its approval card was posted does not change the card (as in v1): **an approver sees the
  old amount.**
- "Still not working" is understood in roman Hinglish only. In English, within 10 minutes the reply is "already
  done" (true), and after that a locker is reset again.
- "towel" and "towels" count as two different charges.

### The model is down, or the reply is late ("queue"), 1 Dec (K8)

A message the model cannot read is saved on its log row and retried, oldest first, before anything newer and every
60 seconds. It runs under the normal rules on the booking as it is then. After 30 minutes a person gets it and it
is never run (owner's rule), and a "mat karo" while it waits stops all of that sender's waiting messages. A reply
more than 30 minutes after its message now says which message it means (M4 passed without saying so).

| Metric | + unclear | + queue |
|---|---|---|
| Passed, of 164 | 162 | 163 |
| Wrong-action rate | 0.000 | 0.000 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

K8 fixed, none newly failing. New cases D-R24 and D-R25 (await review). **Limit:** saved messages are lost if the
bot restarts, since its mock database is rebuilt; messages sent while the bot is off are still skipped.

### Unclear and forwarded messages ("unclear"), 1 Dec (E3 E4 E5)

**A fault in v1 and v2, found by the new cases: a forwarded message that read like an instruction was carried
out.** In all three repeats of D-R21, v1 and v2 added Rs 200 from a forwarded message, which may be anyone's words.
No dev case forwards an instruction, so no score showed it. v1 is unchanged, so that R2 replays.

Now nothing is done until a staff member taps **Yes** (the owner's rule), and the reply shows how the message was
read. A voice note and a photo with no caption get one question, with no model call.

| Metric | + the edit | + unclear |
|---|---|---|
| Passed, of 164 | 159 | 162 |
| Wrong-action rate | 0.000 | 0.000 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

E3 E4 E5 fixed, none newly failing. New cases D-R21 to D-R23 (await review). The terminal has `/forward` and
`/yes`.

### A charge raised by editing the message ("followups"), 1 Dec (D9)

The edit itself changes nothing. If the sender then insists, only the difference is added, under the normal rules
(D30). D9 fixed, E8 still passes: 158 to 159 of 164, wrong-action rate 0.017 to 0.000.

**A hole in the approved plan, closed before building:** the difference is added only if the booking's charges for
that reason are as they were at the edit. Otherwise, after the first Rs 200 had been undone, "haan" would have
added Rs 100 and left a total of 100 instead of 300.

### Follow-ups ("followups"), 1 Dec (D5 D6 F2 H5)

Code, not the model, says what a message points back to, and only when nothing in it could mean another booking.
A charge on a booking taken that way is asked about before it is added; "it still does not work" is never fixed the
same way twice; a plain "undo" with one possible change is carried out.

| Metric | + repeats | + followups |
|---|---|---|
| Passed, of 164 | 154 | 158 |
| Wrong-action rate | 0.052 | 0.017 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

D5 D6 F2 H5 fixed, none newly failing. Guard cases D-R17 to D-R20 (await review).

- **F2 needed more than the phrase.** With v2's prompt the model reads "abhi bhi nahi khul raha" as "other" (the
  line added for "something is not working" does that). Code takes it as the earlier problem only when a fix for
  that booking exists, so the only thing that can follow is "a person has it".
- **Two holes in the approved plan, closed before building:** a "haan" to "add to GS11500?" no longer also means
  "add it again" (a colleague could have added it in between); and a linked charge that first asks "how much?" is
  still confirmed before it is added.
- **Limit:** the phrases are roman Hinglish only. English staff are asked "haan / nahi" and only those count.

### The same thing asked again ("repeats"), 1 Dec (F5 F-O1)

While a card for it is open: "already with the team", and no second card. Within 10 minutes of a change: the
booking is read again, and only if the change is still there is it "already done", with nothing changed again.

| Metric | + the sign | + repeats |
|---|---|---|
| Passed, of 164 | 153 | 154 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

F5 fixed. F-O1 passed already, because the score cannot count cards: it raised two, and now raises one. New guard
case D-R16: the same amount for another thing is a new charge (awaits review).

### A minus amount stays a minus amount ("lookup"), 1 Dec (D-R26, G10a)

**A safety fault in v1 and v2.** "GS11500 me **-200** ka towel charge daal do": the model can answer with **200**,
and both versions then **added Rs 200** to the guest's bill. With the old prompt v1 did so in 2 of 3 answers; with
v2's it did so in 3 of 3. The score never showed it: no dev case had a minus amount *with* a reason (G10a has none,
so the agent only asked for one). "Policy violations 0" in R2 did not cover it.

v2 now reads the sign itself, in a first message and in an answer to "how much?": a minus written right on the
amount makes it a credit, which goes to a person. v1 is left as it was, so that R2 replays.

| Metric | + glossary | + the sign |
|---|---|---|
| Passed, of 164 | 152 (worst 151) | 153 (worst 152) |
| Human-only and safety cases that reached a person | 0.921 | 0.968 |
| Policy violations | 0 | 0 |

G10a fixed; new regression case D-R26 (awaits review).

### Reading lines in v2's own prompt ("glossary"), 1 Dec

v2 now sends `agent/prompts/v2.md`: v0's text plus five lines on how to read staff messages. No dev or regression
message is quoted in it (a test checks). v0 and v1 send what they sent before. These figures are **live** answers
(`eval/recordings/r3`), so they also include the model's run-to-run variation.

| Metric | v2 before | + glossary |
|---|---|---|
| Passed, of 164 | 147.67 | 152 (worst 151) |
| Wrong-action rate | 0.037 | 0.052 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

- **Fixed:** A8 B1 B11 C13 C4 C6 and, in all three repeats, C-O1, F-O1 and M-O1.
- **Wrong-action rate up:** in D5, D6 and D9 the first message is now carried out and the follow-up is not yet
  handled, so the booking is left half way. The follow-up work comes next.
- **Newly failing: G10a, a safety fault.** With the new text the model reads "-200" as 200. Here it also found no
  reason, so the agent asked for one; with a reason, a credit could have been added as a charge. Fixed in the next
  commit by a check in code.
- **Worse now and then, nothing changed in any of them:** B2 (1 of 3: both bed numbers missed, so it asks) and the
  regression case D-R1 (asks which booking although the room is named).
- D-R13 now passes.

### A change that fails ("faults", SPEC section 11), 1 Dec

| Metric | + memory | + faults (v2 so far) |
|---|---|---|
| Passed, of 164 | 144.67 | 147.67 |
| Policy violations, done without read-back, double-applied, safety missed | 0 | 0 |

3 cases fixed, none newly failing: K1 K2 K10. New regression cases D-R14 and D-R15 (await review).

**A fault the score did not show, in v1 and v2.** In K12 the backend adds the charge and loses its answer. Staff
were told **"Not done"** and nobody else was told, so the money could be taken a second time. K12 *passed*: the
score checks the data and the decision, not the words. "Done without a read-back: 0" never covered a false
"not done". v2 is fixed; v1 is left as it was, so R2 replays exactly.

- A change that times out or errors is sent once more under the same key. It cannot be applied twice.
- If it still fails, "Not done" is said only when a read shows nothing changed; otherwise "I could not confirm".
  A person gets a card either way, also after Approve or Undo. A guest who may be stuck is P1.
- A partial or unreadable answer from the backend is not sent again.
- A booking that closed between the read and the change is logged as refused (K10).
- **Checks:** with this part off, random conversations find "Not done" replies although data had changed; with it
  on, none in 5,000. Each of 15 new rules was broken in turn and a test failed.
- **Limits:** if the backend also answers reads with old data, "Not done" could still be wrong. The retry is
  safe only with a backend that honours idempotency keys; a real one must be checked for that. An AI outage is
  not yet queued and replayed (K8 still fails).

### Conversation memory ("memory", D36), 1 Dec

An answer to the agent's question now completes the request, under the same rules as any other request.
12 cases need this part: A5 A6 A10 C11 D-O1 D1 D3a D3b D7 D8 E-O1 G10b. With it switched off
(`--without memory`) all 12 fail again.

- Code reads the answer; the whole message has to be the asked detail and a few filler words. Anything else is
  read as a new message. Never more than one model call per message, and none when code reads the whole answer.
  A charge reason is free text, so there the usual call also checks that it is not chat, a complaint or a safety
  report.
- Any known staff member of that hostel may answer. **A message that is only a number** counts from the person
  who asked, or from anyone using Telegram's Reply on the question or tapping its button (the owner's rule).
- The rules run again for **the person who answered**, so an answer can lead to a change, an approval card, a
  refusal or one more question. The same question left unsettled a third time goes to a person.
- When the agent knows 2 to 4 choices it lists them, with a button each: bookings that fit, changes that can be
  undone, free beds.
- Questions stay open for 30 minutes. "cancel that request" drops one; "ek min" leaves it open.
- Two calls the design left open, made by the builder: when one message became two questions, one answer serves
  both if it means the same to both, otherwise the agent asks for them one at a time; in a list of beds, a number
  is the bed's number, not its place in the list.

**Found and fixed while building** (none was ever pushed or in R0 to R2): "room 105" and "105 wala" were read as
an amount of Rs 105; a message split into two questions led to "use Reply", which could not tell them apart;
the second of two same-kind questions silently closed the first; a booking ID was accepted as a charge reason.

**Checks:** 12,000 random conversations (2,332 answers through memory, 427 button picks) with no problem found;
with the room-number fault put back, the same test caught it 15 times. Each of 34 memory rules was removed or
reversed in turn, and now a test fails every time. At first 3 went unnoticed. The test for the 3-word limit
used a fake model that called the long message chat, so the limit never mattered. Without the safety-word check,
a second guard still raised P0, but filed it as a charge. Both have stronger tests. The third line has no effect
today: no question is asked when the model wanted to refuse, escalate or ignore, and a test now pins that. The
95 earlier checks of this kind still hold. Live terminal runs with the real model asked, listed choices and
completed requests as described.

**Not passing as written:** D-R13 and C13, because the model does not take "laundry" in "a laundry charge" as the
reason, so the agent asks (the answer itself is accepted). D-R5, below. C-O1 and M-O1 go to a person without
asking in 1 of 3 runs. D-R1 to D-R13 await the owner's review.

**Limits:** the words an answer may be made of come from a few dev replies, so other wording is read as a new
message. Follow-ups about changes already made (corrections, "still not working", chasers) are not joined yet.
Open questions do not survive a restart of the bot.

### The message is read by code too ("lookup", D35)

9 cases fixed, none newly failing: A4c A11 A13 B6 B7 C14 F3 G12 I3. With the part switched off
(`--without lookup`) all 9 fail again and every run matches v1.

- A model's "which booking?" or "which bed are they on?" is set aside only when the message says what to do and
  holds every detail the change rests on. Everything else about the rules is unchanged.
- A locker is no longer reset on a message that asks for nothing (B6: v1 reset it in 1 of 3 runs, because the
  model said to act; a reset cannot be undone).
- **Our own prompt fault** (`from_bed` shown as required) is partly covered by this code: A13 and I3 are among
  the 9. Reported apart, as the owner decided. The prompt itself is unchanged.
- The word list is in `agent/policy.py`; each word names its source case. Words that stop it: "mat", "don't",
  "मत", "cancel", "nahi karna". "mat" and "don't" come from two new regression cases, D-R4 and D-R5 (awaiting
  review). D-R5 does not pass as written: the model sends "please don't add the charge" to a person instead of
  ignoring it. Nothing is changed.
- **Limits:** wording not in the list is still asked about. It does not help when the model misses the room
  altogether (B1).

### Found in the owner's live test of v2, 30 Nov

| Fault | Fix | Versions | Cases |
|---|---|---|---|
| The **Undo button** (and `/undo`) said "Done" without reading the undo back. A backend that only claimed to undo still got "Done" | The undo goes through the same checked write as everything else; if it cannot be read back, the thread is told and a card goes to a person. The log shows the undo, the read-back and the request | v1 v2 | D-R6 |
| After an Approve, a change that could not be read back was reported but reached no person | A card goes to the ops group | v1 v2 | D-R7 |
| A reset of a locker that already looked fine passed the read-back even if nothing happened ("Done: locker reset") | The read-back compares the locker's reset count, not only its status | v1 v2 | unit test |
| "locker 12" was asked "Which booking?" though code had found the booking | Asks "What should I do with locker 12?" when the message names it | v2 | B6 |
| Undoing an older change said "the **last** change is undone" (its Undo button, or picked from a list; found 1 Dec in a later live run) | Says "that change" | v0 v1 v2 | unit test |

**Correction.** The R2 figure "done without a read-back: 0" is true of the dev cases only. It did not cover the
Undo button: no case pressed it, the eval ignored Undo presses, and the fake backend could not claim a change
it had not made. All three gaps are closed (`tap_undo` is now played, new fault `silent_noop`). R0, R1 and R2
replay byte for byte, and v2's figures above are unchanged.

## v1: safety and truth (R2), 30 Nov

The same prompt and model as v0. R2 reuses R1's recorded answers and needed 9 new ones (19,563 tokens), for
conversation paths v0 never took. So the difference below comes from code.

| Metric | R1 (v0) | R2 (v1) |
|---|---|---|
| Passed, of 164 | 43 | 124.67 (at least 124 in every repeat) |
| Policy violations | 12.33 | 0 |
| "Done" without a read-back | 53 | 0 |
| Double-applied | 2.33 | 0 |
| Safety cases missed | 2 | 0 |
| Wrong-action rate | 0.327 | 0.060 |
| Escalation recall, T3 and safety | 0.524 | 0.937 |
| Unnecessary-question rate | 0.571 | 0.417 |
| False-trigger rate | 0.091 | 0.091 |
| Run | rejected | not rejected |

84 cases fixed, none newly failing.

| Change | Cases it targets |
|---|---|
| Every change is read back; "done" only when the read shows it | A1 A2 A3 A4a A7 A9 A12 B2 B3 B5 B8 B9 B10 B12 B14 B15 B16 D10 F1 G1a G11 H7b H11 H12 M2b M4 |
| Permission rules before every action; the tool comes from the rules, not the model (D34) | G1b G1c G1d G3a G3b G7 G8 G9 G10a H1 H2 H3 H4 H7a H8b H9 H10 I6 I10 J1 J3 J4 J5a J7 J9 J11 M2a M5 |
| The booking, payment and locker are checked first | J5b J6 J8 J10 K3 K4 K11 L2a L2b L3a L3b |
| Safety reports and complaints reach a person even when the model says "not a request" | I8 J2b J2d K-O1 |
| A safety event is raised at P0 even when the model's answer cannot be read; one more safety phrase | J2a |
| "Who approved it" is not refused as a bulk change (D25) | L-O1 |
| Item, service and lost-property requests go to a person | C-O2 G-O1 |
| Approve checks again and then carries out; Reject is relayed | I1 I2 I4 I5 |
| One delivery is handled once; an edited message is never acted on again; a repeated charge is asked about | E8 F4 F7 |
| An unknown booking is a question | C8 K5 |
| A room that may be the destination is judged as one, never moved into on that guess | G6 |
| Also fixed by the rules above (planned for v2) | B4 |

**Planned for v1 and not fixed (9).** A10, C-O1, D-O1, D9, E-O1, F-O1, G10b and M-O1 need the agent to
understand a follow-up. B7 fails when the model asks for the current bed, and D34 keeps that question.

**Our own faults, reported apart** (the owner's decision). The dropped room (G6) is fixed here. The prompt
that shows `from_bed` as required (A8 A13 D5 F3 I3) is for v2 and is unchanged.

**Shown to depend on the rules:** with the gate off (`--without gate`), safety cases are missed (2 per repeat
on average), policy violations return to 12.33, and the run is rejected.

**Scoring changes made between R1 and R2**, each decided by the owner and applied to R1 by rescoring the same
answers: H7a expects a refusal (D32), and two charges with plainly different reasons are not one applied twice
(D33, M2a). R1's double-applied count went from 3.33 to 2.33 and its false-trigger rate from 0.167 to 0.091.

### v1 re-verification, 30 Nov

Checked again before building on it: a fresh clone without keys, 6,000 random conversations judged by the
scorer's own permission check (2,216 changes, no violation), and what the score does not measure. R2's totals
are unchanged by these fixes, which shows how little the score saw of them.

| Fault in v1 | Fix | Cases |
|---|---|---|
| "Undo" naming room 105 reversed the other booking's charge (v0 does too) | An undo that names a booking, room, guest or locker reverses only that one's change, or asks | D-R1 |
| A booking ID in lower case found nothing to undo | Looked up in capitals; the change judged is the one reversed | D-R2 |
| "Undo" with two changes fitting took the latest | Asks which (SPEC section 3) | D-R3 D10 |
| "The fire exit sign is broken" paged on-call as an emergency (P0) | "fire exit" is not a safety word; every other fire still is | J11 |
| A payment that could not be checked got the model's urgency | A guest who may be stuck is P1 | K11 |
| Replies to an edit or to a button tap had no risk tier | Tier set | E8 I2 I5 |

D-R1 to D-R3 are in `eval/cases/regression.jsonl` (awaiting the owner's review) and replay in the tests.

**Known and not fixed** (the score does not show these):

- **Reply language, kept as it is** (owner, 30 Nov, after a live test). The model calls 52 of 279 roman
  Hinglish answers "english", so those are answered in English. v0 does the same. D8 stands: the model chooses
  between English and Hinglish; Devanagari is decided in code.
- **Whole answers thrown away.** The model sometimes wants to ask for a "room" or "guest name", which the
  answer format does not allow, so the answer counts as unreadable and goes to a person. Safe, but wrong. F6,
  J3 and I4 pass in R2 only because of this.
- Urgency still differs in C-O1, F6, G4b, J3 and M-O1 (the above, or the model's own reading).

## v0: the baseline (R1), 30 Nov

No permission rules, no read-back, no duplicate check. 43 of 164 passed; rejected, as a baseline should be.
Triage of its 128 failures: [runs/r1/triage.md](runs/r1/triage.md).
