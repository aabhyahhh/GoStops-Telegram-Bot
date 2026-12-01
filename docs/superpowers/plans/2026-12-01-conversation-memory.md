# Conversation memory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (inline, no subagents). Steps use
> checkbox (`- [ ]`) syntax.

**Goal:** a short, clear answer to the agent's question completes the request, under the same rules as any other.

**Architecture:** the question is stored on its request row. Before the model is called, `agent/memory.py` tries
to read the message as an answer; if it can, the detail is merged and `gate.serve` runs again. Part `memory`, in v2.

**Tech stack:** Python 3.11, SQLite, python-telegram-bot, pytest. No new dependency.

**Spec:** docs/superpowers/specs/2026-11-30-conversation-memory-design.md and SPEC.md section 8 (D36).

## Global Constraints

- At most one model call per message. None when code reads the whole message as the answer; the charge reason
  also uses the usual call as a check.
- Who may answer lives in `agent/policy.py`.
- Every word list names the dev or regression case each word came from; a test checks it. Nothing from held-out.
- v0 and v1 behave as before; R0, R1, R2 replay byte for byte. So `core.Reply` and the results format do not change.
- A question stays open 30 minutes. A bare number counts only from the asker, or through Reply or a button (D36).
- Regression cases are written before the code that satisfies them.

## Review Focus

1. A message with safety words while a question is open: never read as an answer; raised P0.
2. A colleague's bare "150", not a Reply, while an amount is asked: no charge.
3. A new complete request while a question is open: served as itself, and the old question cannot act later.
4. A button tapped twice, or after the question expired or was answered: nothing happens twice.
5. "GS11303 cancel kar do" while a question is open: a cancellation for a person, not "drop the question".

Each is a test in the task that owns the code.

---

### Task 1: Regression cases and a Reply in cases

**Files:** modify `eval/cases/regression.jsonl`, `eval/run.py` (turn key `reply`), `eval/report.py`; test
`tests/test_memory_cases.py`.

**Produces:** a turn may carry `"reply": true`: it is sent as a Telegram Reply to the last message that asked.
`core.Event(..., reply_to: int | None = None)`.

- [ ] Add D-R8 (a "nahi" to the repeat-charge question: `act`, one charge), D-R9 (chatter while a reason is
  asked: `ignore`, nothing), D-R10 ("150" after 31 minutes: `ignore`, nothing), D-R11 (a complete new request
  while a question is open: `act`, only the new change), D-R12 (another staff member's bare "150": `ignore`),
  D-R13 (the same with `reply`: `act`, Rs 150 added).
- [ ] Test: `test_the_oracle_passes_every_regression_case`, `test_a_reply_turn_points_at_the_question`
  (a recording agent sees `event.reply_to == message_id of the asking turn`). Run: fail on the unknown key.
- [ ] Implement; run `.venv/bin/pytest -q`; commit.

### Task 2: Open questions, who may answer, and "which booking"

**Files:** create `agent/memory.py`; modify `agent/db.py` (`pending` JSON column), `agent/policy.py`,
`agent/core.py`, `agent/gate.py`, `agent/replies.py`; test `tests/test_memory.py`.

**Produces:**
- `policy.QUESTION_MINUTES = 30`
- `policy.may_answer(actor: Actor, hostel: str, *, asker: str | None, bare: bool, pointed: bool) -> bool`
- `memory.Reading(kind: str, updates: dict, bare: bool, needs_model: bool = False)`; kinds `answer`, `drop`,
  `wait`, `yes`
- `memory.read(question: dict, text: str, is_guest: Callable[[str], bool]) -> Reading | None`, pure
- `memory.open_questions(conn, hostel, chat_id, now) -> list[Question]`; `Question(request_id, data)`
- `memory.remember(conn, request_id, data)`, `memory.close(conn, request_id, state)`
- `memory.ANSWER_WORDS: dict[str, dict[str, str]]` (`yes`, `no`, `cancel`, `wait`, `filler`), word -> case ID
- `gate.serve(..., position=0, earlier: Question | None = None)`
- version part `memory` in `VERSIONS["v2"]`

- [ ] Tests, run to see them fail:
  `test_a_booking_id_answers_which_booking_without_a_model_call` (A5: one model call in total, reconciled);
  `test_a_room_or_a_name_answers_too`; `test_an_id_wins_over_a_room` (C-O1);
  `test_a_message_with_anything_else_is_not_an_answer` ("GS11204, aur AC kharab hai" goes to the model);
  `test_safety_words_are_never_read_as_an_answer` -> P0;
  `test_another_hostels_answer_is_ignored_and_the_question_stays` (D3b); unknown sender the same;
  `test_the_rules_use_the_person_who_answered` (management answers -> refuse);
  `test_an_answer_after_30_minutes_is_a_new_message`;
  `test_a_new_request_of_the_same_kind_closes_the_askers_old_question`;
  `test_the_reply_keeps_the_questions_language` ("GS11204" after Hinglish -> Hinglish; Devanagari -> Devanagari);
  `test_the_log_says_which_question_was_answered_and_what_was_read`;
  `test_v1_remembers_nothing`; `test_every_answer_word_comes_from_a_case` (parametrized).
- [ ] Implement. Order inside `Agent.handle`, only when `memory` is on, chat is a hostel, kind is `text`, and the
  text has no safety words: open questions -> readings -> `policy.may_answer` -> one: merge and serve with
  `earlier`; none: carry on to the model. The served event's text is the question's text plus the answer, so
  D35's checks see both; the row's `raw_text` is the same and `parent_id` is the question.
- [ ] `.venv/bin/pytest -q`; replay check (R0 R1 R2 identical); commit with A5 A6 D1 D3b C-O1 D-O1 M-O1.

### Task 3: The other answers, drop and wait

**Files:** modify `agent/memory.py`, `agent/core.py`, `agent/replies.py`; tests in `tests/test_memory.py`.

**Consumes:** Task 2. **Produces:** readings for `to_bed`, `from_bed`, `bed_unavailable`, `locker`, `amount`,
`confirm_amount`, `reason`, `unclear`, `confirm_repeat`.

- [ ] Tests: `test_a_bed_number_answers` (A10, D3a); `test_an_amount_answers` (C13);
  `test_yes_confirms_an_unusual_amount_and_the_rules_run_again` (G10b -> escalate T3);
  `test_another_number_replaces_the_amount_and_is_not_a_confirmation`;
  `test_a_reason_is_taken_only_if_the_model_does_not_call_it_chat` (C11; "good morning" D-R9 -> ignore, open);
  `test_a_reason_that_is_a_safety_report_or_complaint_goes_the_normal_way`;
  `test_what_to_do_needs_an_action_word` ("reset kar do" after B6; "haan" alone does not reset);
  `test_no_to_a_repeat_charge_adds_nothing` (D-R8);
  `test_cancel_that_request_drops_the_question` (D7);
  `test_cancel_naming_a_booking_is_still_a_cancellation_for_a_person` (G4a);
  `test_ek_min_waits` (D2);
  bare numbers: `test_the_askers_bare_number_answers`, `test_a_colleagues_bare_number_does_not` (D-R12),
  `test_a_colleagues_bare_number_through_reply_does` (D-R13),
  `test_reply_does_not_let_another_hostel_answer`.
- [ ] Implement; tests; replay check; commit with A10 C11 C13 D3a D7 G10b D-R8 D-R9 D-R10 D-R11 D-R12 D-R13.

### Task 4: Two open questions, pointing with Reply, and no loops

**Files:** modify `agent/core.py`, `agent/gate.py`, `agent/replies.py`; tests in `tests/test_memory.py`.

- [ ] Tests: `test_a_bare_yes_with_two_open_questions_asks_which` (D8);
  `test_an_answer_that_fits_two_questions_asks_which`; `test_reply_picks_its_question`;
  `test_the_same_question_unsettled_twice_goes_to_a_person_with_both_messages`;
  `test_an_answered_question_cannot_be_answered_again`.
- [ ] Implement `tries` in the stored question: the same question asked a second time after an answer is asked
  once more; a third time becomes a P2 card (`why="unsettled"`). Commit with D8.

### Task 5: Choices, buttons, and Telegram's Reply

**Files:** modify `agent/policy.py` (`View.undo_options`), `agent/facts.py`, `agent/gate.py`,
`agent/memory.py`, `agent/replies.py`, `agent/buttons.py`, `agent/bot.py`, `agent/cli.py`; tests in
`tests/test_choices.py`, `tests/test_bot.py`.

**Produces:**
- `memory.CHOICES_FROM = 2`, `memory.CHOICES_UP_TO = 4`; a stored question has `choices: [{"label", "set"}]`
- `buttons.FollowUp(..., choices: tuple = ())`; button data `pick:<request_id * 10 + n>`
- `core.Agent.pick(request_id: int, n: int, staff_id: str, now) -> tuple[Event, Reply] | None`
- `buttons.Pressed(..., answer: tuple | None = None)`
- `send(...)` returns the sent message's ID; `memory.sent(conn, request_id, message_id)`
- `Adapter.event_from` sets `reply_to` from `reply_to_message.message_id`

- [ ] Tests: `test_which_one_lists_the_changes_that_could_be_undone`;
  `test_typing_the_number_undoes_exactly_that_one` (two charges on one booking too);
  `test_several_matching_bookings_are_listed`; `test_more_than_four_are_not_listed`;
  `test_a_taken_bed_lists_free_beds`; `test_a_button_per_choice_on_telegram`;
  `test_a_button_obeys_the_same_rules` (other hostel -> refused, nothing);
  `test_a_second_tap_or_a_tap_after_expiry_does_nothing`;
  `test_reply_to_the_bots_question_is_seen` (a colleague's bare number then counts);
  `test_the_sender_returns_the_message_id`.
- [ ] Implement; tests; replay check; commit.

### Task 6: Prove it

- [ ] v2 over dev on saved answers: no case newly fails; safety counts 0; `--without memory` makes the fixed
  cases fail again. Any missing recording is a finding, not a reason to record blindly.
- [ ] Fuzz: add replies, picks and several open questions. Invariants: an answer never changes data for someone
  who may not; a colleague's bare number never changes data without Reply; "done" only with a real change.
- [ ] Break-its for each rule; all earlier break-it groups still caught.
- [ ] One live terminal run of an ask-and-answer. CHANGELOG, README, fresh clone, commit.
