# The Rest of v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 20 dev cases that still fail, without a change ever resting on a guess.

**Architecture:** Five more switches in v2's one code path: `glossary`, `repeats`, `followups`, `unclear`, `queue`. Every new permission is a pure function in `agent/policy.py`; looking up earlier requests goes in a new `agent/followups.py`, and the outage store in a new `agent/outage.py` (both because `gate.py` is already 700 lines and each is one concern). The model's schema does not change.

**Tech Stack:** Python 3.11, SQLite, openai SDK on Groq, python-telegram-bot, pytest, ruff. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-01-v2-remaining-design.md` (approved 1 Dec), under `SPEC.md`.

## Global Constraints

- At most one model call per message. Permissions live in `agent/policy.py`.
- Every word list and prompt line names the dev or regression case it came from. None comes from a held-out message. Never open `~/Documents/gostops_heldout*` or `docs/heldout_writing_sheet.md`; never search `docs/` recursively.
- `core.QUESTIONS`, `core.ENTITIES` and `understanding_schema()` do not change. New question kinds (`confirm_linked`, `add_difference`, `forward_yes`) are code's own.
- v0 and v1 behave as before. R0, R1 and R2 replay byte for byte (check after every task).
- Windows: repeats `REPEAT_MINUTES = 10`; linking and questions `QUESTION_MINUTES = 30`; outage `GIVE_UP_MINUTES = 30`; late line `LATE_MINUTES = 30`.
- Done is said only after a read-back. Every new sentence exists in `english`, `hinglish` and `deva` in `agent/replies.py`. English text below is fixed; the other two are the builder's.
- Each task: regression cases first and committed before its code. A new case goes into `tests/test_recheck.py` in a set `NOT_BUILT_YET`, which the task's code commit empties; v1's `AS_WRITTEN` lists each case that needs a part v1 lacks.
- Record only prompts that have no saved answer, never overwriting one: `--live --recordings DIR --base DIR`, the same folder for both.
- Every commit: `ruff check .` and `pytest -q` pass, the staged diff passes the secret and ID scan, message `T6.4: <what> (<case IDs>)` plus the attribution line. Never push without asking.
- Each task adds its switch to `VERSIONS["v2"]`, updates the parts set asserted in `tests/test_lookup.py`, adds a `CHANGELOG.md` line, and updates the SPEC section it changes.

## Review Focus

1. A colleague's loose "haan" while a linked charge awaits confirmation: no money is added. (Task 3)
2. Yes tapped on a forward of something already done minutes ago: "Already done", no second change. (Task 5)
3. A saved message replayed after a person already added that charge by hand: it asks before adding it again. (Task 6)
4. Telegram delivering a saved update again: nothing happens. (Task 6)
5. "locker 12 abhi bhi nahi khul raha" (names the locker, so nothing is linked): still no second reset. (Task 3)

---

### Task 1: Reading fixes (`glossary`) — A8 B1 B11 C13 F5 C4 C6 D5 F-O1 M-O1

D5 and F-O1 also need Tasks 2 and 3 to pass in full.

**Files:** Create `agent/prompts/v2.md`. Modify `agent/core.py` (`system_prompt`, `VERSIONS`, the call in `handle`), `tests/test_recheck.py`, `Makefile` (`r3` target, removed from `STUBS`). Test `tests/test_prompt.py`, `tests/test_scaffold.py`. Record into `eval/recordings/r3/` and `eval/recordings/regression/`.

**Interfaces:**
- Produces: `core.system_prompt(version: str = "v0") -> str` loads `v2.md` for `"v2"`, else `v0.md`. `handle` passes `"v2" if "glossary" in self.on else "v0"`. `make r3` runs `--agent v2 --set dev --repeat $(REPEAT) --recordings eval/recordings/r3 --out runs/r3` and reports it.

`v2.md` is `v0.md` with this block added before `Tools:` (exact copy, then tuned only by editing these lines):

```
Reading these messages:
- Do not ask which bed a guest is on now. The desk reads it from the booking.
- A room number on its own, anywhere in the message, is the room: copy it into room.
- reason is the item or purpose that a charge or request is for, in the sender's own words. Do not leave it null when the message names one.
- A report that an app or device is not working, with nothing else, is still a request: intent other, action ask. So is an instruction that points to something the message does not contain, such as doing what was done before. Never fill the gap yourself.
- To ask which booking, room or guest is meant, use asked booking.
```

- [ ] **Step 1: Failing tests** in `tests/test_prompt.py`:
  - `test_v2_only_adds_lines_to_v0`: the lines of `v0.md` appear in `v2.md` in order; `system_prompt("v0") == system_prompt("v1") != system_prompt("v2")`.
  - `test_no_case_message_is_in_the_v2_prompt`: for every turn of dev and regression cases with 3 or more words, `run._normalised(text)` is not in `run._normalised(system_prompt("v2"))`.
  - `test_without_glossary_v2_sends_the_old_prompt`: the first message the model gets, for `version="v2", without=("glossary",)`, has system text `system_prompt("v0")`.
- [ ] **Step 2:** `pytest tests/test_prompt.py -q` → the three fail (no `v2.md`).
- [ ] **Step 3:** Add `v2.md` and the code above. Prompt tests pass.
- [ ] **Step 4: Try the wording live** on `A8,B1,B11,C13,F5,C4,C6,D5,F-O1,M-O1,F6,I4,J3`, `--repeat 3`, recordings in the scratchpad. Read each saved answer. Expected: each line's cases answer as the line says. A line that does not work is reworded; no case message is copied in.
- [ ] **Step 5:** One live pass over all dev cases into the scratchpad. List cases that pass in all three repeats of `runs/r2` and fail now. Reword only if the cause is a new line. After 3 full passes, stop tuning and report what is left.
- [ ] **Step 6:** Record the final wording: dev ×3 into `eval/recordings/r3`; the regression set ×3 into `eval/recordings/regression`. Point `tests/test_recheck.py` v2 at them and correct `AS_WRITTEN["v2"]` to what the replay shows, with a reason for each ID.
- [ ] **Step 7:** `make r3` replays with no key. R0–R2 replay identical. Break-it: `--without glossary` on the fixed cases → they fail.
- [ ] **Step 8:** Commit.

### Task 2: Repeats (`repeats`) — F-O1 F5

**Files:** Create `agent/followups.py`, `tests/test_repeats.py`. Modify `agent/db.py` (column `requests.booking_id TEXT`), `agent/gate.py` (`serve`), `agent/policy.py`, `agent/replies.py`, `agent/core.py`.

**Interfaces:**
- `policy.REPEAT_MINUTES = 10`; `policy.reason_words(reason) -> set` (today's `_reason_words`, made public).
- `policy.CARD_ONLY = {"service_request", "maintenance_report", "money_authority", "complaint", "lost_property"}`.
- `followups.same_ask(intent: str, entities: dict, booking_id: str | None) -> tuple | None`. "Where" is `booking_id`, else `("room", room)`, else None. Charge: amount and reason words. Bed move: `to_bed`, `to_room`. Locker: `locker`. ID, payment, check-in, early check-in: needs a booking. `CARD_ONLY`: reason words. Anything missing, or any other intent → None.
- `followups.Earlier(request_id: int, state: str, priority: str | None, action: SimpleNamespace | None)`, `state` `"open"` (pending card) or `"done"` (`action.tool`, `action.result` from `actions`, made ≤ 10 minutes ago, not undone).
- `followups.find_repeat(conn, hostel, request_id, key, now) -> Earlier | None`, newest first.
- `serve` saves `booking_id` on the row when `len(view.matches) == 1`, and checks for a repeat when: the switch is on; the intent is not `safety_event`; the model's action is not `refuse` or `ignore`; `repeat_confirmed` is not set; and the rules say act, confirm or escalate, or their reason is `repeat_charge`.
- Replies: `repeat.open` "Already with the team. A person has it." → `escalate`, the card's priority, no new card. `repeat.done` "Already done, so I have not changed anything again. {done}" → `act`, `claims_done=False`, only if `verify.shows(...)` holds on the fresh view (`view.checkin` for early check-in, else `view.matches[0]`); `{done}` is `done_line` of the stored action.

- [ ] **Step 1: Case** `D-R16` (act, `GS11500: [100, 100]`): "GS11500 pe 100 ka soap charge add karo", 2 minutes later "GS11500 pe 100 ka towel charge add karo". Record what is missing; commit.
- [ ] **Step 2: Failing tests** `tests/test_repeats.py`:
  - same charge 2 minutes later → `act`, bill `[300, 200]`, "Already done" in text, not `claims_done`
  - 11 minutes later → `ask`, `confirm_repeat`
  - same amount, other reason → both added
  - same service request while its card is open → `escalate`, one card, "Already with the team"; also from a colleague
  - item request with no reason twice → two cards; card rejected then asked again → a new card
  - the change was undone, or no longer shows in the read → normal rules (not "Already done")
  - two safety events → two cards; model says `refuse` → refused; `repeat_confirmed` → added
  - without `repeats` → today's replies
- [ ] **Step 3:** run → fail. **Step 4:** implement. **Step 5:** all tests pass; R0–R2 identical; dev replay shows no always-passing case lost.
- [ ] **Step 6:** Commit.

### Task 3: Follow-ups (`followups`) — D5 D6 F2 H5

**Files:** Modify `agent/policy.py`, `agent/followups.py`, `agent/memory.py`, `agent/gate.py`, `agent/buttons.py` (`WHY["still_failing"]` = "the agent's fix did not hold, so it was not repeated"; card note), `agent/core.py` (`_serve_all` passes `alone`), `agent/replies.py`. Create `tests/test_followups.py`.

**Interfaces:**
- `policy.LINK_PHRASES = {"same_booking": {"usi booking": "H5"}, "and_also": {"aur": "H5", "bhi": "H5"}, "correction": {"sorry": "D5", "chahiye tha": "D5"}, "still": {"abhi bhi": "F2"}}`.
- `policy.pointing_back(text) -> str | None`. `and_also`: first word `aur` and `bhi` present. `correction`: both phrases present. Checked in the order `still`, `same_booking`, `correction`, `and_also`.
- `policy.may_link(kind: str, intent: str, entities: dict, text: str) -> bool`. Intents: `same_booking` any of `BOOKING_INTENTS`; `and_also` `add_charge`; `correction` `bed_move`; `still` `locker_reset, id_upload_issue, payment_stuck, checkin_diagnose, early_checkin_approve`. False if entities hold `booking_id, room, guest_name` or `locker`; if any word containing a digit is not the request's `amount, to_bed` or `from_bed`; or on a `NOT_TO_BE_DONE` or safety word.
- `followups.names_a_guest(conn, hostel, text) -> bool`: any word is a first or full name of a guest in the hostel.
- `followups.source(conn, hostel, chat_id, sender, update_id, now) -> Source | None`, `Source(request_id, intent, entities, booking_id)`: the sender's latest earlier message here with a row not ignored, ≤ 30 minutes old, whose rows all name one and the same `booking_id`.
- `followups.fix_tried(conn, hostel, intent, booking_id, now) -> str | None`: `"carded"` (pending card) else `"changed"` (an action, not undone) for that intent and booking in the last 30 minutes.
- `gate.serve(..., position=0, earlier=None, alone=True)`. Linking: only when `alone` and `earlier is None`, before `_open`. It fills `booking_id` (and `locker` for a `still` locker reset whose source is a locker reset); `still` also needs `source.intent == intent`. It sets `answered` only when the model asked `booking`. Every reply to a linked request starts with `linked.from` "{booking}, from your earlier message:".
- "Still" (linked or named), before the repeat check: `carded` → `repeat.open`; `changed` → no change; line `still.again` "I already tried a fix on {booking}, so I have not repeated it. Now: {state}." plus a card, `why="still_failing"`, priority `_urgency(intent, wanted)`.
- Money rule: linked `add_charge` and the settled action is `act` → ask `confirm_linked`, `ask.confirm_linked` "Add Rs {amount} ({reason}) to {booking}? haan / nahi". `memory.read` for it: yes-and-filler → `{"linked_confirmed": True, "repeat_confirmed": True}` with `bare=True` (so only the asker, or a Telegram Reply, counts); no-and-filler → drop. If the same charge is already on the bill today, the rules' `confirm_repeat` is asked instead. A card for a linked request carries `snapshot["linked"] = True`, shown as "Notes: booking taken from an earlier message".
- `memory.ANSWER_WORDS["undo"] = {"undo": "D6"}`; `memory.is_plain_undo(text) -> bool`. In `serve`, for `undo`: a model `ask` is answered when the message is a plain undo and `view.undo_choices == 1`.

- [ ] **Step 1: Cases** `D-R17` (ask, `GS11500: [100]`: soap 100, then "usi booking pe 100 ka towel charge bhi"), `D-R18` (ask, `[100]`: the second message from `u4`), `D-R19` (ask, `[100]`: the second after 31 minutes), `D-R20` (ask, `[100]`: "usi booking pe 100 ka towel charge bhi, 2 baar", with a number the request does not explain). Record; commit.
- [ ] **Step 2: Failing tests** `tests/test_followups.py`:
  - plain undo with one change → done; with two → the list; "undo mat karo" → not done
  - each phrase links the sender's latest booking; the reply names it
  - no link: colleague; 31 minutes; another chat; the sender's later message was about no booking or two; leftover number ("usi booking pe 100 ka towel charge 204"); a guest's name in the text; two requests in the message; "mat"; wrong intent for the phrase
  - linked charge under the cap → asks; asker's "haan" adds it once; "nahi" adds nothing; colleague's loose "haan" adds nothing; colleague's Reply "haan" adds it
  - linked charge over the cap → card at once, with the note (H5 shape: bill ends `[300, 400]`, two cards)
  - "abhi bhi" after a reset → card, resets stays 1, state said; again → "Already with the team", still one card; "locker 12 abhi bhi nahi khul raha" → same, no second reset
  - model's caution other than the booking question stands (`refuse`, `escalate`)
  - every `LINK_PHRASES` word is in the case it names
  - without `followups` → today's replies
- [ ] **Step 3:** fail. **Step 4:** implement. **Step 5:** tests pass; record missing dev and regression prompts; D6 F2 H5 D5 replayed and each result reported; R0–R2 identical; nothing always-passing lost.
- [ ] **Step 6:** Commit.

### Task 4: A charge raised by editing (`followups`) — D9 E8

**Files:** Modify `agent/followups.py`, `agent/memory.py`, `agent/policy.py`, `agent/gate.py`, `agent/core.py` (edit path), `agent/replies.py`. Test `tests/test_followups.py`.

**Interfaces:**
- `followups.edited_charge(conn, event, wanted: list) -> Edit | None`, `Edit(booking_id, reason, made: int, total: int, action_id: int)`: the message's chain made exactly one change, an `add_charge` not undone; the edit is one `add_charge` with an integer amount, the same `booking_id` (or room) and the same reason words as the first reading.
- Higher: reply `edit.already` + `edit.more` "If the total should be Rs {total}, say so." Decision `act` `T0`. Remember `add_difference` with entities `{booking_id, amount: total - made, reason, repeat_confirmed: True, linked_confirmed: True}` and `total`. A later edit closes an earlier one.
- `memory.ANSWER_WORDS["insist"] = {"total": "D9", "lagana": "D9"}`. `add_difference` accepts: yes, filler and insist words, and no number but `total`; with at least a yes, or `total` the word and the number. A bare number does not.
- `policy.may_answer(..., only_asker: bool = False)`; `add_difference` passes True.
- Lower: if the change is automatic and ≤ `UNDO_MINUTES` old, add `edit.lower` "To lower it, send undo, then send the right amount."; else a card, `why="edit_lowered"` ("an edit lowered a charge"), priority P2, decision `escalate`.

- [ ] **Step 1: Failing tests:** 200→300 then the D9 words → bill `[300, 200, 100]`; "haan" → same; 200→400 → exactly 200 more; difference over the cap → card; colleague's "haan" → nothing; 31 minutes → nothing; edit changing booking or reason → no offer; edit alone → `act`, nothing added (E8); lower within 30 minutes → undo offered, later → card; without `followups` → today's reply.
- [ ] **Step 2:** fail. **Step 3:** implement. **Step 4:** tests pass; D9 and E8 pass on replay; R0–R2 identical.
- [ ] **Step 5:** Commit.

### Task 5: Ask when unclear, and Yes on a forward (`unclear`) — E3 E4 E5

**Files:** Modify `agent/core.py` (`handle`), `agent/gate.py` (`offer_forward`, `_carry_one`, `take_answer`), `agent/memory.py`, `agent/policy.py`, `agent/buttons.py` (`_details` → `details`), `agent/cli.py` (`/yes`, `/forward TEXT`, print `pressed.answer`), `agent/replies.py`, `README.md`. Create `tests/test_unclear.py`. Test `tests/test_cli.py`.

**Interfaces:**
- Only for `policy.belongs(actor, hostel)` in a hostel chat with no safety word. Before the model call: `voice` → `ask.voice` "I cannot listen to voice notes. Please type it.", flag `unsupported_modality`; `photo` with blank text → `ask.photo` "Which room or booking is this, and what happened?". Neither is remembered.
- `gate.offer_forward(agent, event, sender, row, language, wanted: list, started) -> Reply` for `kind == "forward"` with requests to serve and no safety event. One row; flags `forwarded`, plus `guest_relations` if any intent is `complaint`. Reply `ask` (`asked="unclear"`): `ask.forward` "This message was forwarded, so I have not done anything. If you wish me to act on it, tap Yes." then one line per request: the intent as words, then `buttons.details(entities)` joined with ", ".
- Remembered as `forward_yes`, `intent="forward"`, with every request in `all` and one choice `{"label": "Yes", "line": "Yes", "set": {}, "numbered": False}`.
- `policy.NEEDS_POINTING = {"forward_yes"}`: such a question is left out of `take_answer` unless the message is a Telegram Reply to it, including the "which one?" and "cancel" paths. `memory.read` accepts only yes-and-filler for it.
- Yes (button, `/yes`, or the typed reply): for each stored request, a model `ignore` becomes `act`; `serve` runs with the event's text set to the forwarded text, the tapper as sender, `earlier=question`, so nothing is linked or re-asked of the model. Closed on first use.

- [ ] **Step 1: Cases** `D-R21` (ask, no change: forward "GS11500 pe 200 ka towel charge add karo"), `D-R22` (act, `[200]`: the same, then `"haan"` with `"reply": true`), `D-R23` (ignore, no change: the same, then a loose "haan"). Record; commit.
- [ ] **Step 2: Failing tests** `tests/test_unclear.py`:
  - voice and bare photo → one question, no model call, voice flagged; photo with caption → as text; unknown sender → today's reply
  - forwarded charge → nothing changes, text has the offer and "Rs 200", one `pick:` button labelled Yes
  - Yes → added once, `claims_done`; second tap → "no longer points to anything"; another hostel's staff → not allowed; after 31 minutes → gone; management taps → refused by role; over Rs 500 → approval card
  - forwarded complaint with model `ignore` → flag `guest_relations`; Yes → card P1
  - already added by a typed message 2 minutes before → "Already done"
  - forwarded safety words → P0 at once, no button; forwarded chatter → silence
  - a loose "haan" with this and one other question open answers the other one
  - without `unclear` → today's replies; through `bot.Adapter`, the Yes button sends the done reply
  - CLI: `/forward …` then `/yes` prints the done reply
- [ ] **Step 3:** fail. **Step 4:** implement. **Step 5:** tests pass; E3 E4 E5 pass on replay; R0–R2 identical.
- [ ] **Step 6:** Commit.

### Task 6: Model outage and late messages (`queue`) — K8 M4

**Files:** Create `agent/outage.py`, `tests/test_outage.py`. Modify `agent/core.py`, `agent/policy.py`, `agent/bot.py`, `agent/cli.py`, `eval/run.py` (`run_case`), `agent/buttons.py` (`WHY["outage"]`), `agent/replies.py`.

**Interfaces:**
- `policy.GIVE_UP_MINUTES = 30`, `policy.LATE_MINUTES = 30`; `policy.takes_back(text) -> bool` (a `NOT_TO_BE_DONE` word).
- `outage.save(conn, request_id, event)` keeps the event in `requests.pending` with `state="queued"`; `outage.waiting(conn, chat_id=..., hostel=...) -> list[Saved(request_id, event, at)]`, oldest first.
- `Agent.catch_up(now: datetime, incoming: core.Event | None = None) -> list[tuple[Event, Reply]]`; `[]` without `queue`. Oldest first: older than 30 minutes → card (`why="outage"`, "the agent could not read this message for 30 minutes and will not act on it", P2) and `queued.gave_up` "I could not read your message from {time} for 30 minutes, so a person has it now. I will not act on it."; a sender whose `incoming` takes back is skipped; otherwise `handle(replace(event, received_at=now), saved=request_id)`, stopping at the first `LLMUnavailable`. The new row has `parent_id=saved`; the reply starts `late.about` "About your message from {time}:" (IST, HH:MM).
- `Agent.handle(event, *, saved: int | None = None)`. With `queue`:
  - model unavailable, no safety word → save; `act` `T0`, outcome `failed`, `queued` "I can't read messages right now. I have saved yours and will handle it. No need to send it again."
  - while something in this chat is waiting, a new message is saved without a model call
  - an edit of a waiting message replaces its text: `queued.edited` "I have saved your change."
  - a message that takes back, from a sender with waiting messages → one card with all their texts, all closed, `escalate` P2, `queued.taken_back` "I have not run your waiting messages. A person has them all."
  - `received_at - sent_at > 30 minutes` and a non-ignore reply → the `late.about` line (M4)
- Adapters call `catch_up(now, event)` and send those replies before `handle(event)`. `bot.Adapter.retry() -> None` (async) sends `catch_up(now())`; `main` starts a task in `post_init` calling it every 60 seconds and cancels it in `post_stop`; an error in it is logged and the loop goes on.
- `run_case` calls `catch_up` before each message, and once more one minute after the last; each pair is added to the exchanges.

- [ ] **Step 1: Cases** `D-R24` (escalate, no change: llm `down`; a charge, then "wo charge mat lagana" 1 minute later), `D-R25` (ignore, no change: llm `down`; a charge, then chatter after 31 minutes). Record; commit.
- [ ] **Step 2: Failing tests** `tests/test_outage.py`: saved and acknowledged; replayed once, with the late line; not replayed twice; still down → stays, order kept; newer message not handled first; safety words never wait; edit replaces; take-back → nothing runs, one card; 31 minutes → card, never run later; charge added by hand meanwhile → asks before adding again; Telegram redelivery of the saved update → `None`; M4 shape has the late line; without `queue` → today's "send it again"; `Adapter.retry` sends the replayed reply, and a failure in it does not stop the next one.
- [ ] **Step 3:** fail. **Step 4:** implement. **Step 5:** tests pass; K8 M4 K7 pass on replay (record the one missing prompt); R0–R2 identical.
- [ ] **Step 6:** Commit.

### Task 7: Prove it and freeze R3

**Files:** `runs/r3/`, `eval/recordings/r3/`, `CHANGELOG.md`, `README.md`, `SPEC.md`.

- [ ] **Step 1:** Fill any missing prompts, then `make r3` with no key; `make compare A=r2 B=r3`. Expected: policy violations, double changes, unverified "done" and missed safety = 0. Report every dev case still failing, and every one that passed all repeats in R2 and does not in R3.
- [ ] **Step 2:** For each new switch, `--without <part>` on dev; list the cases that then fail.
- [ ] **Step 3:** Random-conversation checks over all five parts (scratchpad): no change on a booking the message or its link does not name; no automatic linked charge; nothing run from a forward without a Yes; no saved message run after hand-over; no "not done" when something changed. First confirm the unmodified code passes each break-it set, then remove each new guard and see it caught.
- [ ] **Step 4:** Fresh clone: `make test lint smoke r1 r2 r3` with no key; `git status` clean.
- [ ] **Step 5:** Commit; tag `v2-understanding` locally. Ask before pushing or tagging the remote.
- [ ] **Step 6:** Report to the owner, with Telegram steps for the Yes button, a follow-up and a plain undo.
