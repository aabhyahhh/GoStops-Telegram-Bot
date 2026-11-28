# Hostel Ops Agent (GoStops take-home)

Telegram agent that watches hostel ground-staff groups and RESOLVES tech/ops requests through tools
(mock bookings DB + fake APIs), escalates what it must not do alone, logs every request, and improves
through a measured feedback loop. Deadline: Friday 4 Dec 2026. Full design: docs/hostel-ops-agent-plan.pdf

## Non-negotiables
- Minimal. One Python service, SQLite, one LLM, ~9 tools. No vector DB, no agent framework, no queue.
- All permissions live in CODE (agent/policy.py), never only in the prompt. No refund/cancel/discount tool exists.
- Reply text is built from tool results. Say "done" only after a read-back verify.
- Every failure found becomes a regression case in eval/cases/. Every fix commit lists the case IDs it targets.
- Never commit keys. GROQ_API_KEY lives in .env (gitignored); ship .env.example only.

## Stack and LLM
- Python 3.11+, python-telegram-bot (async), openai SDK pointed at Groq.
- base_url=https://api.groq.com/openai/v1 , key from GROQ_API_KEY , model from LLM_MODEL (env, never hard-coded:
  Groq's model lineup and deprecations change; confirm tool-calling support in console.groq.com/docs/models).
- Groq limits are small (check console.groq.com/settings/limits). Therefore: ONE LLM call per request
  (structured understanding), compact prompt, retry with backoff on 429, and record/replay of LLM responses
  (eval/recordings/) so reviewers reproduce every run with no key.

## Mock policy (fixed by the interviewer)
- T0 lookups/diagnostics: auto. T1: charge <= Rs 500, same-dorm bed move to a free bed, locker reset, ID retry,
  reconcile a verified payment: auto + verify + log + undo.
- T2: charge Rs 501-2,000, cross-dorm-type move, early check-in approval: button confirm first.
- T3 human only: refund, waiver, discount, cancel, date/name change, charge > Rs 2,000, different-gender dorm,
  other hostel's booking, bulk edits, anything lowering what a guest owes.
- Cumulative cap per booking per day = Rs 500 for auto charges. Safety events (injury, theft, harassment) skip
  tools, alert on-call at highest priority.

## Language rule
Staff write Devanagari -> reply in Devanagari. Staff write roman Hinglish -> reply in roman Hinglish.
English -> English. Short sentences, one question at a time.

## Layout
agent/ (bot.py core.py policy.py tools.py db.py prompts/ lessons.py), mock/ (seed.py faults.py),
eval/ (cases/dev.jsonl heldout.jsonl generate.py simulate.py score.py run.py compare.py report.py recordings/),
runs/ (frozen outputs r0..r5), tests/, SPEC.md, CHANGELOG.md, README.md, REVIEWER_GUIDE.md, Makefile.

## How to work here (skills)
- grill-me: before any decision I have not made yet. One question at a time, with a recommended answer.
- superpowers: brainstorm -> write plan -> TDD (tests first, watch them fail) -> systematic debugging -> verify
  before claiming done. Policy, tools and harness are always test-first.
- context7: "use context7" before writing code against python-telegram-bot, openai/Groq SDK, pytest, sqlite3.
- Do not generate test cases and the code that passes them in one step. Cases first, reviewed, then code.

## Definition of done
`make smoke`, `make r1 r2 r3 heldout stress` run from a clean checkout; runs/SUMMARY.md matches; policy
violations = 0 in R2 onward; REVIEWER_GUIDE steps all verified; Telegram bot and CLI both work.

## Submission (4 items)
1. GitHub link  2. Try-it path: Telegram bot to add to a test group, plus local CLI  3. 5-minute Loom:
live Telegram demo, then the feedback loop in action  4. One-page note: design, allowed/not allowed and why,
metrics, next steps with real access.
