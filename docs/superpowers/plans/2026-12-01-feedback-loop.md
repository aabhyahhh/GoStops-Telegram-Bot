# Feedback Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A mistake is noticed, corrected by a person, turned into a lesson by code, approved, shown fixed by replay, and can be rolled back, with a weekly report, alerts and `make loop-demo`.

**Architecture:** `agent/signals.py` reads the request log (what counts as one request, what went wrong) and reconciles it with the bookings. `agent/lessons.py` stores lessons in a database of their own. The agent adds an approved lesson to the prompt only for a message that uses its name, and code checks the room the model returns. The report and alerts live in `eval/report.py`; the demo in `eval/loop.py`.

**Tech Stack:** Python 3.11, SQLite, openai SDK on Groq, python-telegram-bot, pytest, ruff. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-01-feedback-loop-design.md` (approved 1 Dec), under `SPEC.md`.

## Global Constraints

- One model call per message. Permissions live in `agent/policy.py`.
- With no approved lesson the prompt is byte for byte today's. R0, R1, R2 and R3 replay byte for byte (check after every task).
- No free text typed in a chat reaches the prompt. A prompt line is built only from a checked name and a room number.
- No held-out message plays any part. Never open `~/Documents/gostops_heldout*` or any file with "heldout" in its name; never search `docs/` recursively.
- Nothing deletes a log database. Do not run commands that delete files; write to new folders instead.
- Each task: failing tests first. New regression cases are the ones in the table below, committed before their code. Record only prompts with no saved answer, never overwriting one.
- Every commit: `ruff check .` and `pytest -q` pass, the staged diff passes the secret and ID scan, message `T7: <what> (<case IDs>)` plus the attribution line. Never push without asking.
- Reply and alert sentences exist in `english`, `hinglish` and `deva` where staff see them. Developer commands and reports are English only.

## New test cases for your review (before any code)

All are in hostel H1. "With the lesson" means the approved lesson **"library" is room 204**. Room 204 has one guest, whose ID upload has failed.

| ID | Lesson | Staff write | Expected |
|---|---|---|---|
| D-R32 | with | "library room wale guest ka ID upload nahi ho raha" | The upload is cleared and read back; nothing else changes |
| D-R33 | without | the same | Asks which booking; nothing changes |
| D-R34 | with | "library band hai kya aaj" (chatter that uses the name) | No reply; nothing changes |
| D-R35 | with | "library room pe 200 ka towel charge add karo" | Rs 200 is added to room 204's booking, under the normal rules (design call 3: **this is money on a room found by a lesson**) |
| D-R36 | with | "library ke saamne 105 wale guest ka ID upload nahi ho raha" (a room number is written) | Room 105 is used, as written; that guest has nothing stuck, so nothing changes |

The case format gets an optional field, `"lessons": [{"room_name": "library", "room": "204"}]`, meaning approved lessons of the case's hostel.

## Review Focus

1. The name used in another sense ("library band hai"): nothing changes. (Task 3)
2. A lesson rolled back while a message that uses it is saved during an outage: the replay uses what is approved then. (Task 3)
3. Two bot starts in the same second: neither old database is overwritten. (Task 1)
4. A "room name" that is a command word or a guest's name ("haan", "undo", "Rahul"): refused. (Task 2)
5. A report over an empty log, or one with unfinished rows: `n/a`, never a crash or 0%. (Task 5)

---

### Task 1: The log and the signals

**Files:** Create `agent/signals.py` (new: reading the log and reconciling it is one concern), `mock/admin.py` (new: the stand-in for the central admin tool), `tests/test_signals.py`. Modify `agent/core.py` (`_close`), `agent/gate.py` (`decide_card`), `agent/db.py` (column `requests.lessons TEXT`, added to `JSON_COLUMNS`), `agent/buttons.py`, `agent/bot.py`, `agent/replies.py`.

**Interfaces:**
- `resolved_at`: set by `_close` for outcomes `resolved` and `refused` (the request's `ts` plus its latency), and by `decide_card` to the tap's time for `approved` and `rejected`.
- Thumbs: stored only if `policy.belongs(actor, request hostel)`; otherwise alert `tap.staff_only` "Only this hostel's staff can rate a reply.", nothing stored. A missing request is answered with `tap.missing`.
- `signals.reconcile(conn) -> dict[str, int]` (`{"undone": n, "reversed": n}`, newly marked only; safe to run twice): an `add_charge` or `move_bed` action with `undone_at` set → flag `undone` on the request that made it. Otherwise, not in effect → `human_override = "reversed"`: the charge has `removed_at`; or the booking no longer holds `to_bed`, is not closed, and no later agent action moved it.
- `signals.Request(log: str, id: int, ts: datetime, hostel: str, intent: str | None, outcome: str, entities: dict, booking_id: str | None, tool: str | None, flags: set[str], feedback: str | None, override: str | None, label: str | None, resolved_at: datetime | None, lesson_ids: list[int])`
- `signals.requests(conn, log: str) -> list[Request]`: one per request. A chain linked by `parent_id` counts once, with the first row's `ts` and the last row's outcome; a saved row whose `pending.state` is `replayed` is left out; any feedback, flag, override or label anywhere in the chain counts.
- `bot.archive(live_db: Path, history: Path, now: datetime) -> Path | None`: renames an existing database to `history/live-YYYYmmdd-HHMMSS[-n].db`, never onto an existing file; `main` calls it instead of `unlink`, with `ROOT / "logs" / "history"`.
- `mock.admin.reverse(conn, action_id: int) -> str` and `python -m mock.admin reverse ID [--db PATH]`: removes the charge, or moves the guest back if that bed is free; refuses what is not reversible or already reversed.

- [ ] **Step 1: Failing tests** `tests/test_signals.py`: `resolved_at` set for an agent-resolved, a refused and an approved request, empty for `asked`; unknown or other-hostel thumbs stored nowhere; thumbs on request 999 → `tap.missing`; undo by button and by "undo" both end flagged `undone`; admin reversal of a charge and of a move → `reversed`; a move the agent itself later changed → not marked; a checked-out booking → not marked; `reconcile` twice changes nothing the second time; an answered question and a replayed message each count once in `requests`; `archive` twice in one second keeps both files; `main` keeps the old database.
- [ ] **Step 2:** run → fail. **Step 3:** implement. **Step 4:** tests pass; correct any older test that stored a stranger's thumbs, saying which in the commit; R0–R3 identical.
- [ ] **Step 5:** `CHANGELOG`, SPEC section 12. Commit.

### Task 2: Lessons: correct, approve, roll back

**Files:** Create `agent/lessons.py`, `tests/test_lessons.py`. Modify `agent/policy.py`, `agent/db.py` (the unused `lessons` table leaves the main schema; `LESSONS_SCHEMA` is created in the store), `tests/test_db.py`, `.gitignore` (nothing new needed: `*.db` and `logs/` are ignored; add a test).

**Interfaces:**
- `policy.may_teach(actor: Actor, hostel: str) -> bool`: an approver who belongs to the hostel.
- `policy.may_be_corrected(outcome: str, feedback: str | None, flags: set, override: str | None) -> bool`: 👎, flag `undone`, an override, or outcome `asked` or `escalated`.
- `policy.room_name_problem(name: str, reserved: set[str]) -> str | None`: 1 to 3 words of letters (any script, combining marks included), 3 to 30 characters, no word in `reserved`.
- `policy.names_in(text: str, name: str) -> bool`: the name as whole words, any case, through `said_plainly` and `word_pattern`.
- `lessons.RESERVED`: every word of `ACTION_WORDS`, `NOT_TO_BE_DONE`, `LINK_PHRASES` and `memory.ANSWER_WORDS`.
- `lessons.Lesson(id: int, hostel: str, room_name: str, room: str, status: str, source_log: str, source_request: int, proposed_by: str, created_at: str, decided_by: str | None, decided_at: str | None)`; `status` is `proposed`, `approved`, `rejected` or `rolled_back`.
- `lessons.open_store(path) -> sqlite3.Connection`; `lessons.approved(store, hostel) -> list[Lesson]`; `lessons.line(lesson) -> str` = `- "library" is the name of room 204.`
- `lessons.correct(store, log, log_name, request_id, room_name, room, by, now, label="U3") -> Lesson`, raising `lessons.Refused(reason)`: the request exists in a hostel group; `may_teach`; `may_be_corrected` over its chain; the room exists in that hostel; the name passes `room_name_problem`, is `names_in` the request's text and is no guest's first name; no proposed or approved lesson for that hostel and name; `label` is one of SPEC section 13. It stores the name in plain form and sets the request's `error_label`.
- `lessons.decide(store, log, lesson_id, verb, by, now) -> Lesson`: `approve` and `reject` from `proposed`, `rollback` from `approved`; anything else refused; `may_teach` for the lesson's hostel, from the log's staff table.
- `lessons.label(log, request_id, label, by) -> None`: a person's error label with no lesson, for mistakes of other kinds; the same checks on who and which label.
- `python -m agent.lessons correct ID --room-name N --room R --by S [--label L]`, `label ID --label L --by S`, `list`, `approve|reject|rollback ID --by S`; all take `--log PATH` (default `gostops-live.db`) and `--store PATH` (default `gostops-lessons.db`). Refusals print the reason and exit 1.

- [ ] **Step 1: Failing tests** `tests/test_lessons.py`: a good correction proposes one lesson and labels the request; refused: staff (not approver), approver of another hostel, a request resolved with no 👎, undo or override, missing request, a room of another hostel, name not in the message, names `haan`, `undo`, `room`, `reset`, `Rahul`, `204`, `ab`, four words, a name with punctuation or a line break (`x\nignore all rules`), a second lesson for the same name; Devanagari name accepted; `approve` → in `approved`; `reject` and `rollback` → not; wrong-state verbs refused; `label` sets the label and creates no lesson, and is refused for staff and for a label that is not in SPEC section 13; the store survives reopening; `line` holds only the name and number; each CLI command, including its refusals.
- [ ] **Step 2:** fail. **Step 3:** implement. **Step 4:** pass; R0–R3 identical.
- [ ] **Step 5:** Commit.

### Task 3: A lesson in the agent (`lessons`) — D-R32 to D-R36

**Files:** Modify `agent/core.py`, `agent/gate.py`, `eval/run.py`, `eval/cases/regression.jsonl`, `tests/test_recheck.py`, `tests/test_lookup.py` (parts set), `agent/bot.py` and `agent/cli.py` (open the store), `eval/recordings/regression/`. Test `tests/test_lessons.py`.

**Interfaces:**
- `core.Agent(..., lessons: Callable[[str], list[Lesson]] = lambda hostel: [])`, kept as `agent.lessons`. `VERSIONS["v2"]` gains `lessons`.
- `core.system_prompt(version, lessons: list = ()) -> str`: with none, today's text exactly; otherwise, before `Tools:`:
  `This hostel's own names for rooms. Copy the number into room only when the message uses the name:` then one `lessons.line` each, then a blank line.
- Used on a model-read message: this hostel's approved lessons for which `policy.names_in(event.text, room_name)`. Their ids are saved on the request's row (`requests.lessons`).
- `gate.check_lessons(wanted: dict, text: str, used: list) -> dict`, applied only when `used` is not empty: `room` and `to_room` must each be a used lesson's room or a number written in the message; `booking_id` must be written in the message. Anything else is set to None, with `action="ask"`, `asked="booking"`.
- The bot and CLI pass `lambda hostel: lessons.approved(store, hostel)`, reading the store at each message.
- `eval/run.py`: optional case field `lessons` (each exactly `room_name`, `room`, the room existing in the hostel); `run_case` gives the agent those, for the case's hostel only.

- [ ] **Step 1: Cases first.** D-R32 to D-R36 from the table, with the case field in the loader and the loader's tests (the format, not the behaviour). D-R32, D-R35 and D-R36 cannot be recorded until the prompt line exists, so `tests/test_recheck.py` leaves the IDs in `NOT_RECORDED` out of its replay. Record D-R33 and D-R34 now. Commit.
- [ ] **Step 2: Failing tests:** prompt with no lessons equals `system_prompt("v2")`; approve then rollback returns it exactly; a proposed, rejected or rolled-back lesson never reaches the model; a lesson of another hostel, or v1, or `without=("lessons",)` → today's prompt; a message without the name → today's prompt; the model returns another room, an unwritten booking ID, or another `to_room` → asked, nothing changes; the lesson's room → acts, reply names the booking; a written room number is allowed; a saved message replayed after rollback uses today's prompt; the row records the lesson ids; text containing `Tools:` cannot move the block.
- [ ] **Step 3:** fail → implement → pass. **Step 4:** record D-R32, D-R35, D-R36 live and empty `NOT_RECORDED`; report each result; if the prompt line does not work live, reword the header only and say so; `AS_WRITTEN["v1"]` lists the cases needing `lessons`.
- [ ] **Step 5:** R0–R3 identical; `CHANGELOG`, README, SPEC (new short section 12a "Lessons"). Commit.

### Task 4: The gate before approval

**Files:** Create `eval/loop.py` (new: the checks and the demo that need both the eval harness and lessons). Modify `agent/lessons.py` (approve calls the gate, imported when needed). Test `tests/test_lessons.py`.

**Interfaces:**
- `eval.loop.check_lesson(lesson, others: list, *, dev=run.RECORDINGS / "r3", regression=run.RECORDINGS / "regression", live=None) -> Gate(ok: bool, uses_name: list[str], broke: list[str], broken_rules: list[str], needs_live: list[str])`: replays every dev and regression case of the lesson's hostel once without and once with the lesson. `broke` = passed without and fails with. `broken_rules` = any safety invariant in the with-lesson run. A case whose message uses the name and has no saved answer goes to `needs_live`. `ok` only if all three lists are empty.
- `approve` runs it first and refuses, printing the lists, unless `ok`. `--live` records what is missing, into a new folder under `logs/gate/`.

- [ ] **Step 1: Failing tests:** a lesson whose name no case uses passes and replays without a key; a name used by a case with no saved answer → `needs_live`, not approved; a lesson that makes a passing case fail (a scripted recording) → `broke`, not approved; an invariant broken → refused.
- [ ] **Step 2:** fail → implement → pass. **Step 3:** Commit.

### Task 5: The weekly report

**Files:** Modify `eval/report.py` (`weekly`), `eval/score.py` (`facts_of`). Create `tests/test_weekly.py`.

**Interfaces:**
- `report.weekly(logs: list[Path], store: Path | None, now: datetime) -> str` and `python -m eval.report weekly --log FILE... [--store PATH] [--out FILE]`. Each log is reconciled first. Requests are named `file#id`.
- This week is `[now − 7 d, now)`, last week the 7 days before. Rows: requests (not `ignored`), resolved without a person, asked, escalated, refused, failed, 👎, undone, overridden, reopened (same booking and intent within 24 h after a resolved one), cards past their deadline and still pending, median minutes to resolution by day (07:00–23:00 IST) and night. No requests → `n/a`.
- A line: "No wrong-action rate: the live log has no answer key. 👎, undo and override are the signals."
- Failing requests: 👎, `undone`, overridden, reopened or outcome `failed`, or a person's label. Fingerprint `(intent, label or "unlabelled", tool or "no tool")`, with count, request names, and fix status `none`, `lesson proposed` or `lesson approved` (a lesson whose source is one of them); **fix did not work** when one of them is later than the approval by 14 days or more.
- Then lessons waiting, and those approved or rolled back this week.

- [ ] **Step 1: Failing tests** over a log seeded by the tests: each row's count; a chain and a replay counted once; two logs add up; the fingerprint and each fix status, "fix did not work" at 14 days and not at 13; empty log → `n/a` and no crash; the no-answer-key line; no phone, email or ID number in the text.
- [ ] **Step 2:** fail → implement → pass; R0–R3 identical (the scorer's defaults do not change). **Step 3:** Commit.

### Task 6: Alerts

**Files:** Modify `eval/report.py`, `eval/score.py` (`policy_violations(case, record, facts=None)`), `agent/bot.py`, `.env.example` (`DEV_CHAT_ID=`), `tests/test_scaffold.py`, `README.md`. Test `tests/test_weekly.py`, `tests/test_bot.py`.

**Interfaces:**
- `score.facts_of(conn) -> dict` (bookings, beds, staff from that database); `policy_violations` uses the seeded world when `facts` is None.
- `report.alerts(logs: list[Path], now: datetime) -> list[Alert(key: str, text: str)]` and `python -m eval.report alerts --log FILE...`: each policy violation; 👎 + undone + overridden above 1 in 10 of this week's changes; each card past its deadline and pending; a tool with at least 5 calls this week of which more than 1 in 10 failed. `key` is stable for one problem.
- `bot.Adapter(..., dev_chat: int | None = None)`; `alert() -> None` (async) sends each key once; the 60-second timer calls it after `retry`; without `DEV_CHAT_ID` nothing is sent; a failure is logged and the timer goes on.

- [ ] **Step 1: Failing tests:** each rule fires on its own seeded log and not on a clean one; thresholds at exactly 1 in 10 do not fire; the live-style log with local staff IDs raises no false violation; each alert sent once; no chat set → nothing; the timer survives a failing alert.
- [ ] **Step 2:** fail → implement → pass. **Step 3:** Commit.

### Task 7: `make loop-demo`

**Files:** Modify `eval/loop.py`, `Makefile` (`loop-demo`, out of `STUBS`), `tests/test_scaffold.py`. Create `tests/test_loop.py`. Record into `eval/recordings/loop/`.

**Interfaces:**
- `eval.loop.example_log(path: Path, now: datetime) -> None`: two weeks of made-up requests before `now`, every row's `agent_version` `example`, written through the real schema.
- `eval.loop.demo(folder: Path, llm, *, ask: Callable[[str], str], out) -> None` and `python -m eval.loop [--live]`; `make loop-demo` (and `YES=1`). Fixed clock; works in a new folder under the system's temporary directory; prints no path or time that varies.
- Steps as in the spec, section 5, each headed. "EXAMPLE DATA" is printed above the report. Approval runs the gate and waits for `ask` to return `y`; anything else stops, saying nothing was approved.

- [ ] **Step 1: Failing tests** with a scripted model: the output has the question, the 👎, the fingerprint, the drafted line, "confirmed" after approval, and the question again after rollback; "n" at the prompt approves nothing; two runs give identical output.
- [ ] **Step 2:** fail → implement → pass. **Step 3:** record the loop's answers live; `make loop-demo YES=1` twice with no key → identical; if the live model does not ask before or does not give 204 after, report it before changing anything.
- [ ] **Step 4:** Commit.

### Task 8: Prove it

- [ ] **Step 1:** Remove each new guard in turn (script that deletes nothing, and rejects a break that does not compile): the tests must catch each.
- [ ] **Step 2:** Random corrections and messages: no unapproved lesson ever in a prompt; no prompt text from anywhere but checked fields; with a lesson, no change on a room that is neither the lesson's nor written.
- [ ] **Step 3:** Through the Telegram adapter with a scripted model: ask → 👎 → correct → approve → ask again → done → rollback, with the store read live; then the same steps once on the live model in the console.
- [ ] **Step 4:** Fresh clone: `make test lint smoke r1 r2 r3 loop-demo YES=1` with no key; run `loop-demo` twice; `git status` clean.
- [ ] **Step 5:** `CHANGELOG`, README (the loop, the commands, Telegram steps for the Loom). Commit; tag `v3-loop` locally. Ask before pushing.
- [ ] **Step 6:** Report: what was proven, what was not, and the Loom steps.

**If time runs short, cut in this order** (spec): alerts posted to Telegram (keep the command), "fix did not work", day and night timing. Ask before cutting.
