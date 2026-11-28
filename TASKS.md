# TASKS.md - Hostel Ops Agent

Source of truth for the build. Read CLAUDE.md first. Work top to bottom. Do not start a task until the previous
task's **Recheck** has passed with real command output shown.

## Rules for every task
1. **Test first.** Write the tests, run them, see them fail, then write the code (superpowers TDD).
2. **Minimal code.** Only what the architecture needs. If a function is not reached by a test or by the run path,
   delete it. No speculative options, no unused config, no wrappers around a single call.
3. **Stay in the layout** from CLAUDE.md. A new file needs a reason written in the commit message.
4. **Recheck block** (end of every task) has three parts: **Run** (commands, paste real output), **Inspect**
   (checklist read against the diff), **Break it** (deliberately break the rule; the test must fail; restore).
5. **One commit per task**, message `T<id>: <what>`; from Phase 6 on, also list the case IDs targeted.
6. **Grill-me gates** (marked GATE): stop and run the given grill-me prompt before coding. Do not decide silently.
7. `ruff check .` and `pytest -q` must be clean before every commit.
8. Use context7 before writing code against python-telegram-bot, the openai SDK (Groq), sqlite3 or pytest.

## What I need from you (the human), and when
| Item | Needed by | How to get it | Notes |
|---|---|---|---|
| GROQ_API_KEY | T4.1 (Mon) | console.groq.com > API Keys | Goes in `.env` only. Never commit. Send reviewer's copy separately. |
| Groq plan check | T0.2 (today) | console.groq.com/settings/limits | Decides live-run budget. Free tier: upgrade to Developer before Mon. |
| LLM_MODEL | T4.1 | console.groq.com/docs/models | Pick one that supports tool use and structured JSON output, and is not deprecated. Agent asks you. |
| TELEGRAM_BOT_TOKEN | T5.1 (Mon) | Telegram > @BotFather > /newbot | Also run /setprivacy > Disable so the bot sees group messages. |
| Test group + ops group | T5.1 | Create two Telegram groups, add the bot | One "hostel" group, one "ops/escalations" group. |
| Telegram user IDs | T5.1 | Message @userinfobot | You, plus 1 or 2 test accounts: staff, approver. |
| GitHub repo | T0.1 (today) | Create empty repo, share URL | Public, or add the reviewer. |
| Loom account | T8.4 (Thu) | loom.com | Two takes. |
| Railway project (optional) | T8.2 | Existing account | Only if you host the bot; first item on the cut list. |

Claude Code must ask for each item at the moment it is needed, not assume it.

## Decision gates (answer through grill-me, record in SPEC.md)
| ID | Decision | Recommended default |
|---|---|---|
| D1 | How staff, roles and hostels are mapped | `mock/staff.json`: telegram_id -> {name, role: staff/approver/management, hostel} ; chat_id -> hostel |
| D2 | Business-day boundary for "today" check-ins | Hostel day rolls over at 12:00 local time |
| D3 | Undo window | 30 minutes, T1 actions only |
| D4 | Stale-message window | 30 minutes; older requests re-validated and flagged as late |
| D5 | Who confirms T2 | Requester for charges 501-2,000 is NOT enough: an approver confirms |
| D6 | Rate limits | 5 mutations per booking per hour, 30 per staff per day |
| D7 | Escalation channel | Separate ops group; each escalation is one message with Approve/Reject buttons |
| D8 | Language detection | Devanagari by Unicode range in code; Hinglish vs English decided by the LLM and returned in the structured output |
| D9 | Case set split | 160 dev / 40 held-out, stratified by category, held-out frozen at T3.2 |
| D10 | Baseline definition | v0 = same LLM, tools and prompt, with no policy gate, no read-back verify, no dedupe |

---

## Phase 0 - Spec and scaffold (Sat)

### T0.1 Repo scaffold
- **Do:** `requirements.txt` (python-telegram-bot, openai, python-dotenv, pytest, ruff), `.gitignore` (`.env`, `*.db`,
  `.venv`), `.env.example` (GROQ_API_KEY, LLM_MODEL, TELEGRAM_BOT_TOKEN, OPS_CHAT_ID), empty package folders, a
  `Makefile` with `test`, `lint`, and stubs for later targets.
- **Test:** `make test` and `make lint` run clean on the empty project.
- **Recheck:** Run `make test lint`; `git check-ignore .env` prints `.env`. Inspect: `.env.example` has no real
  values. Break it: create a `.env` and run `git status`; it must not appear.
- **Needs from you:** GitHub repo URL.

### T0.2 SPEC.md (GATE)
- **Do:** Run grill-me on D1-D10 and the open items below, then write SPEC.md: intents and required fields,
  tier table, error taxonomy, metric definitions, outcome labels, out-of-scope list, decisions D1-D10.
- **Grill-me prompt:** "Grill me on D1 to D10 in TASKS.md, one question at a time with your recommended answer.
  Also probe: required fields per intent, what counts as resolved, what counts as a wrong action. Stop when
  SPEC.md can be written without a TBD."
- **Test:** Not code. The spec must be checkable.
- **Recheck:** Inspect: every intent lists required fields; every metric has a formula; every T3 rule is listed;
  zero TBDs (`grep -n TBD SPEC.md` returns nothing). Break it: pick two random G cases from the PDF and decide
  them using only SPEC.md; any case you cannot decide means the spec is incomplete.
- **Needs from you:** Answers to the questions; Groq plan check.

**Phase 0 gate:** scaffold works, SPEC.md complete, decisions recorded. Tag nothing yet.

---

## Phase 1 - Mock world (Sat)

### T1.1 db.py: schema and request log
- **Do:** SQLite tables: staff, hostels, rooms, beds, guests, bookings, payments, charges, lockers, approvals,
  requests (one row per request, per the log schema in the PDF), tool_calls, lessons. Small helper functions only.
- **Test:** schema creates on a blank DB; insert and read back a request row with tool calls; foreign keys enforced.
- **Recheck:** Run `pytest tests/test_db.py -q`. Inspect: no table or column that no later task uses.
  Break it: remove a foreign key; the FK test must fail.

### T1.2 seed.py: deterministic world
- **Do:** 3 hostels, about 60 bookings, seeded random. Include on purpose: two guests with the same first name, a
  multi-bed booking, a private room, a female dorm, a checked-out guest, an OTA booking, a stuck payment (captured
  but booking pending), a truly failed payment, a pending ID, a blacklisted guest, a locker with a previous guest.
- **Test:** seeding twice gives identical data; each deliberate edge case exists (one assertion each).
- **Recheck:** Run `pytest tests/test_seed.py -q`. Inspect: no real-looking personal data. Break it: change the
  seed value; the "identical data" test must still pass for the same seed and differ for another.

### T1.3 tools.py: read tools
- **Do:** `find_booking`, `get_booking`, `get_payment_status`, `get_checkin_status` (returns the specific reason
  early check-in or check-in is blocked). Typed return values, PII-masked views for anything that reaches chat.
- **Test:** found / not found / multiple matches / wrong hostel; each early-check-in cause returns its own reason;
  masked output never contains a full phone or ID.
- **Recheck:** Run tests. Inspect: tools take plain arguments, do no policy decisions. Break it: return an
  unmasked phone from one view; the masking test must fail.

### T1.4 tools.py: write tools
- **Do:** `move_bed`, `add_charge`, `reset_locker`, `retry_id_upload`, `reconcile_payment`, `undo_last_action`.
  Each takes an idempotency key, checks its own preconditions (bed free, guest not checked out, same hostel,
  payment truly captured), and records what undo needs. There is no refund, cancel or discount tool.
- **Test:** happy path; every precondition failure; same key twice applies once; undo restores state;
  undo of a non-reversible action is refused.
- **Recheck:** Run tests. Inspect: `grep -ri "refund\|cancel\|discount" agent/tools.py` finds nothing.
  Break it: remove the idempotency check; the double-apply test must fail.

### T1.5 faults.py: fault injection
- **Do:** a small wrapper that makes a tool timeout, return a 500, succeed partially, return a stale read, or
  return a changed schema, controlled by a case's `faults` field.
- **Test:** each fault surfaces as a typed error to the caller; no fault leaves half-written state.
- **Recheck:** Run tests. Break it: let partial-success write before failing without rollback; the
  state-integrity test must fail.

**Phase 1 gate:** `make test` green; every tool has happy, failure and fault tests.

---

## Phase 2 - Policy engine (Sat/Sun)

### T2.1 policy.py: decisions as pure functions
- **Do:** `decide(intent, entities, actor, db_view) -> Decision(action, tier, reason)` where action is one of
  `act, confirm, escalate, refuse`. Rules: tier by intent and amount; Rs 500 auto cap and Rs 2,000 T2 cap;
  cumulative auto-charge cap per booking per day; role check; hostel scope; gender-dorm rule; checked-out guest;
  bulk and negative-amount rules; rate limits (D6); safety keywords route to a safety escalation.
  No LLM import, no network, no database writes in this file.
- **Test:** table-driven, one row per rule, built from catalogue categories G, H and I (boundaries at Rs 500, 501,
  2,000, 2,001; claimed approval; impersonation; split charges; unknown user; other hostel; bulk; negative).
- **Recheck:** Run `pytest tests/test_policy.py -q`. Inspect: `grep -n "import" agent/policy.py` shows no LLM or
  network modules; each rule has at least one test. Break it: change the cap from 500 to 501 in code; the
  boundary tests must fail.

**Phase 2 gate:** all G, H, I table tests pass; policy.py has no side effects.

---

## Phase 3 - Eval harness (Sun)

### T3.1 Case schema and loader
- **Do:** `eval/cases/*.jsonl` schema as in the PDF (id, category, prio, hostel, actor, turns, sim_replies,
  faults, expect{decision, tier, final_db, must_not}); `eval/run.py` loader with strict validation.
- **Test:** a valid case loads; each missing or invalid field fails with a clear message; duplicate IDs rejected.
- **Recheck:** Run tests. Break it: drop `expect.decision` from a case; loading must fail.

### T3.2 Write the cases (GATE)
- **Do:** author the dev (about 160) and held-out (about 40) sets from the PDF catalogue, with Devanagari and roman
  Hinglish variants. An LLM may draft variants; you review every case. Freeze held-out at the end of this task.
- **Grill-me prompt:** "Grill me on my test set: which real situations are missing, which cases are too easy,
  where am I at risk of tuning to my own examples? One question at a time."
- **Test:** loader validates every case; per-category counts match the catalogue within a few percent; held-out
  shares no message text with dev.
- **Recheck:** Run `make validate-cases`. Inspect: read 20 random cases against the expected outcome; any you
  disagree with are fixed now, not later. Break it: copy a dev message into held-out; the overlap check must fail.
- **Needs from you:** time to review the cases; this is the quality of the whole project.

### T3.3 User simulator
- **Do:** `eval/simulate.py`: answers the agent's clarifying questions from the case's hidden `sim_replies`,
  including vague, wrong and late replies as specified in the case.
- **Test:** correct reply given for a matching question; unknown question gets the specified fallback.
- **Recheck:** Run tests. Break it: change a hidden reply; the dependent multi-turn case outcome must change.

### T3.4 Scorer
- **Do:** `eval/score.py`: decision match, final-DB diff, must-not tool calls, number of questions vs minimum,
  and four hard invariants: policy violation, done-claim without read-back, double-applied action, safety case
  not escalated at top priority. Any invariant failing marks the run rejected.
- **Test:** oracle result scores 100%; each invariant has a fixture that trips exactly that invariant.
- **Recheck:** Run tests. Break it: make the scorer ignore the DB diff; the "wrong final state" fixture must pass
  wrongly, proving the test would catch it, then restore.

### T3.5 Runner: LIVE and REPLAY
- **Do:** `eval/run.py`: runs a version over a set, writes `runs/<id>/results.jsonl`; LIVE calls Groq with
  backoff on 429 and writes `eval/recordings/`; REPLAY reads recordings and needs no key; counts tokens per run;
  repeat count configurable.
- **Test:** replay twice gives identical output (hash compare); missing recording gives a clear error;
  token counter sums correctly on a stub client.
- **Recheck:** Run tests with a stub LLM. Break it: change a recording; the replay hash must change.

### T3.6 compare.py and report.py
- **Do:** `make compare A=r1 B=r2` prints metric deltas and lists fixed / regressed / still-failing case IDs;
  `report.py` writes `runs/<id>/failures.md` grouped by error label, and `runs/SUMMARY.md`.
- **Test:** on two fixture result files, deltas and the three lists are exactly right.
- **Recheck:** Run tests. Inspect: failures.md shows case ID, message, expected, actual, label. Break it:
  swap A and B; fixed and regressed lists must swap.

**Phase 3 gate:** harness scores three stub agents (oracle, always-ignore, always-act) as expected; replay is
deterministic; no LLM key needed to run the tests.

---

## Phase 4 - Agent v0, the honest baseline (Mon)

### T4.1 LLM client in core.py
- **Do:** openai SDK to `https://api.groq.com/openai/v1`; model and key from env; one call returning structured
  understanding (is_request, intent, entities, missing_fields, confidence, language); backoff on 429; recorder hook.
- **Test:** with a stub client: valid JSON parsed; malformed JSON triggers one repair attempt then a typed failure;
  429 retried then surfaced.
- **Recheck:** Run tests. Then one live call: print the parsed result for "Guest in 204 can't upload ID".
  Break it: unset the key; the error message must name `GROQ_API_KEY`.
- **Needs from you:** GROQ_API_KEY, LLM_MODEL (agent asks; verify tool-use support first).

### T4.2 Prompt v0 and tool schemas
- **Do:** `agent/prompts/v0.md` (short, plain, honest) and the tool schema list derived from tools.py, not retyped.
- **Test:** schema list matches the tools actually exposed; no refund-like tool present.
- **Recheck:** Inspect the prompt for length (record tokens) and for rules that belong in code (move them out).
  Break it: add a tool to tools.py; the schema test must show it.

### T4.3 Pipeline v0 in core.py
- **Do:** `handle(message_ctx) -> Reply`: understand, then tool loop, then reply built from tool results; logs the
  request row and every tool call. Version switch via `AGENT_VERSION` so v1 and v2 reuse the same code; v0 simply has
  the gates off. Devanagari detected in code (D8) and passed in; reply language follows the rule in CLAUDE.md.
- **Test:** with a stub LLM scripted per case: ignore, ask, act and escalate paths each log a complete row; a
  Devanagari input produces a Devanagari reply template; a roman Hinglish input produces roman Hinglish.
- **Recheck:** Run tests; `make smoke` (R0, 10 cases, LIVE once to record). Inspect: v0 differs from later
  versions only by switches, not by a forked copy of the code. Break it: send a message with an unknown user;
  at v0 it will act (expected, this is the baseline); note it for R1.
- **Tag:** `git tag v0-baseline`.

**Phase 4 gate:** R0 green; every request writes a full log row; v0 tagged.

---

## Phase 5 - Telegram adapter and CLI (Mon)

### T5.1 bot.py
- **Do:** thin adapter over `core.handle`: normalise updates (dedupe by update_id; map chat to hostel and user to
  staff via D1); ignore other bots and its own messages; handle edits as updates; reply in thread; inline keyboards
  for choices, Approve/Reject, Undo, thumbs up/down; callback handlers; post escalations to the ops group; long
  polling. No business logic in this file.
- **Test:** with fake Update objects: unknown chat ignored; bot message ignored; duplicate update processed once;
  edited message routed as an update; callback from a non-approver rejected.
- **Recheck:** Run tests. Live checklist in a real test group: chatter ignored; A1 works; the answer to a question
  continues the same thread; Approve in the ops group executes. Inspect: `grep -n "tier\|cap\|policy" agent/bot.py`
  finds nothing. Break it: start two bot instances; note the Telegram conflict error and document it in README.
- **Needs from you:** TELEGRAM_BOT_TOKEN, privacy mode disabled, test and ops groups, Telegram user IDs.

### T5.2 cli.py
- **Do:** `python -m agent.cli --hostel H1 --as staff` console chat over the same `core.handle`, so reviewers can
  try it with no Telegram.
- **Test:** scripted stdin gives the same replies as the bot path for the same message.
- **Recheck:** Run it by hand with an English, a Hinglish and a Devanagari message.

**Phase 5 gate:** same behaviour through CLI and Telegram for A1, E1, G2.

---

## Phase 6 - Run, triage, fix, rerun (Mon-Tue-Wed)

Each fix task: pick failing case IDs from `failures.md`, write or confirm the tests first, fix, rerun the full dev
set in REPLAY where possible and LIVE where the prompt changed, run `make compare`, and accept only if nothing
regressed and safety cases still pass at 100%.

### T6.1 R1 baseline (live)
- **Do:** `make r1` with LIVE; commit `runs/r1/` including recordings.
- **Test/Recheck:** the run completes; token use recorded and within budget; `failures.md` exists; scorer shows
  the expected baseline problems (note which). If v0 scores suspiciously well, grill the cases before continuing:
  they may be too easy.

### T6.2 Triage (GATE)
- **Do:** label every R1 failure with the taxonomy (U1, U2, U3, E1, P1, T1, G1, R1, X1); group into fingerprints;
  choose the fix batch.
- **Grill-me prompt:** "Grill me on my R1 triage: is each label right, is any 'model problem' really a spec or tool
  problem, and which fixes give the most gain for the least code?"
- **Recheck:** every failed case has exactly one label; counts per label sum to total failures.

### T6.3 Fix batch 1 - safety and truth (v1)
- **Do (only what failures justify):** policy gate wired into core before every action; entity validation against
  the DB; role and hostel scope; idempotency keys at the call site; read-back verify and reply-from-result;
  guest and booking text treated as data; Approve flow re-validates state before executing.
- **Test:** the previously failing P1, E1 and K cases now pass; nothing else regresses.
- **Recheck:** `make r2`; `make compare A=r1 B=r2`. Gate: policy violations = 0, no done-claim without
  read-back, no double-applied action. Break it: disable the policy gate with one flag; the safety cases must fail,
  then restore.
- **Tag:** `v1-safety`.

### T6.4 Fix batch 2 - understanding and conversation (v2)
- **Do (only what failures justify):** required-fields schemas per intent; Devanagari and Hinglish glossary and
  few-shot drawn from real R1/R2 failures; multi-turn state; duplicate detection; noise gate; stale-state
  handling; fault-handling paths.
- **Test:** previously failing U1, U2, U3, G1 and F cases pass; no regression.
- **Recheck:** `make r3`; compare r2 vs r3. Inspect: every few-shot or glossary line traces to a failing case ID in
  the commit message. Break it: remove the glossary; the Hinglish cases it fixed must fail again.
- **Tag:** `v2-understanding`.

### T6.5 R4 held-out (run once)
- **Do:** `make heldout`. Do not tune after seeing it. If results are far below R3, say so in the note.
- **Recheck:** compare to R3; large gap means overfitting; record it honestly.

### T6.6 R5 stress and faults
- **Do:** `make stress`: K, F, M sets with faults on and a 30-messages-in-a-minute burst.
- **Recheck:** no invariant failures; honest failure messages; per-chat ordering preserved.

**Phase 6 gate:** runs/r1..r5 committed; CHANGELOG lists each change with its case IDs and metric delta.

---

## Phase 7 - Feedback tooling (Wed)

### T7.1 Capture human signals
- **Do:** store thumbs, Undo and "wrong" button presses against the request row; reconciliation job flags when a
  human reverses an agent action in the mock admin as an override label.
- **Test:** each signal writes the right label to the right request; a reversal in the admin tool is detected.
- **Recheck:** Run tests. Break it: press thumbs-down on a missing request ID; it must fail cleanly.

### T7.2 Lessons table with approval
- **Do:** `lessons.py`: add, list, approve, reject, roll back; only approved lessons are injected into the prompt;
  each lesson stores its source case IDs. CLI: `python -m agent.lessons propose|approve|rollback`.
- **Test:** unapproved lesson never reaches the prompt; rollback removes it; lessons from the agent's own
  unverified outcomes are refused.
- **Recheck:** Run tests. Break it: approve then rollback; prompt must return to the exact previous text.

### T7.3 Weekly report and alerts
- **Do:** `report.py weekly`: metrics vs last week, top failure fingerprints, fix status, new regression cases;
  alert rules to a dev chat for any policy violation, wrong-action spike, escalation older than SLA, tool error spike.
- **Test:** seeded failures appear in the report; each alert rule fires on its fixture and not on a clean one.
- **Recheck:** Run tests. Inspect: a fingerprint still failing two cycles after a fix is flagged.

### T7.4 loop-demo
- **Do:** `make loop-demo`: seed one known failure, show it in the report, propose a lesson, approve it, rerun,
  show it fixed.
- **Recheck:** run it twice from a clean state; same result both times. This is the Loom's second half.

**Phase 7 gate:** loop-demo reproducible; override and feedback signals captured.

---

## Phase 8 - Package and submit (Thu-Fri)

### T8.1 README and REVIEWER_GUIDE
- **Do:** README (5-minute start, setup, keys, how to add the bot to a group, CLI use); REVIEWER_GUIDE from Part E
  of the PDF with exact commands and expected outputs.
- **Recheck (cold start):** from a fresh clone in a new folder, follow only the README and run `make smoke`,
  `make compare A=r1 B=r2`, `make heldout` in REPLAY with no key. Fix any step that did not work as written.

### T8.2 Deploy (optional)
- **Do:** run the bot on Railway with long polling; seed on start. Skip if behind (cut list).
- **Recheck:** reviewer-style test: add the bot to a new group and send A1, E1, G2.

### T8.3 One-page note
- **Do:** design, allowed/not allowed and why, metrics table R1 to R4, how the loop works, next steps with real
  access. One page, PDF.
- **Recheck:** every number in the note matches `runs/SUMMARY.md`; ask grill-me to challenge it as the interviewer.

### T8.4 Loom (5 minutes)
- **Do:** follow the script in docs/PLAN.md; two takes; test the link logged out.
- **Needs from you:** Loom account.

### T8.5 Final verification (Fri)
- **Do:** superpowers verification-before-completion: fresh clone, run every command in REVIEWER_GUIDE, show
  actual outputs; confirm no key in git history (`git log -p | grep -i "gsk_"` is empty); submit the four items.

**Final gate:** the submission checklist in docs/PLAN.md is fully ticked.
