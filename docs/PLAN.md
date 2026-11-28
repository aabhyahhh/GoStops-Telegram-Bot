# 7-day plan to Friday 4 Dec (today = Sat 28 Nov)

| Day | Work | Exit check |
|---|---|---|
| Sat 28 | Phase 0 grill-me, SPEC.md. Phase 1 mock world + faults. Phase 2 policy.py test-first. | Policy tests for all G/H/I cases pass. |
| Sun 29 | Phase 3 eval harness: case schema, simulator, DB-diff scorer, record/replay, compare. Write dev (160) and held-out (40) cases. Grill-me on the case set. | Harness correctly scores a trivial good agent and a deliberately bad one. |
| Mon 30 | Phase 4 agent v0 (honest baseline) on Groq. Phase 5 Telegram adapter + CLI. R0 smoke. First live R1 run (watch token budget). | R0 green. R1 recorded and committed. |
| Tue 1 Dec | Triage R1 with the error taxonomy. Fix batch 1 (v1: policy gate, validation, verify, idempotency, injection isolation, approvals). R2. | Policy violations 0. Compare table r1 vs r2. |
| Wed 2 Dec | Fix batch 2 (v2: slots, Devanagari/Hinglish glossary from real failures, multi-turn, dedupe, noise gate). R3. Feedback tooling: thumbs/undo, lessons table + approve, weekly report, loop-demo. | R3 improves, no regression. loop-demo works end to end. |
| Thu 3 Dec | Held-out R4 (run once). Stress R5. Deploy bot. README, REVIEWER_GUIDE, one-page note. Record Loom (2 takes). | Clean-checkout dry run succeeds. |
| Fri 4 Dec | Buffer only. Re-verify from a fresh clone, send the four items. | Submitted. No new features. |

## Token budget (Groq limits are the constraint)
Check your tier at console.groq.com/settings/limits. The docs page I could read listed gpt-oss-120b at
30 RPM / 8K TPM / 200K tokens per day (tier label unclear). Rough maths, to be measured on the first run:
~1.2K tokens per request x 160 cases = ~190K tokens per full live run, so one full live run per day on a
200K/day limit, and 8K TPM means ~25 minutes per run. Mitigations: one call per request, short prompt,
live only for R1, R2, R3, R4 (once each), replay for everything else, run 1 repeat live (3 in replay only).
If the limit is the free tier, upgrade to the Developer tier before Monday.

## Cut list if behind (in this order)
1. R5 stress: shrink to K and F sets only.  2. Auto-proposed lessons: keep manual lessons with approve flow.
3. Held-out 40 -> 30.  4. Hosted bot: keep CLI + run-it-yourself Telegram instructions.
Never cut: policy tests, R1->R2->R3 story, held-out run, REVIEWER_GUIDE, one-page note.

## Loom (5:00)
0:00-0:30 Problem, what the agent may and may not do, and why (refunds are not a tool).
0:30-2:15 Live Telegram: chatter ignored; ID upload fixed; vague bed move -> one question -> done -> Undo;
         a Devanagari message answered in Devanagari; refund escalated with summary; Approve in ops chat.
2:15-4:30 Feedback loop: open runs/r1/failures.md, pick one policy failure, show its taxonomy label, the fix
         commit, make compare r1 r2 (violations -> 0), then the loop-demo: failure in weekly report, lesson
         proposed, approved, rerun, fixed. Show held-out numbers.
4:30-5:00 Metrics that matter, honest limits (mock world), next steps with real access.

## One-page note (headings)
1. Design (one diagram, one paragraph)  2. Allowed / not allowed, and why (tier table)
3. Metrics: R1 -> R2 -> R3 -> held-out table, with what each metric protects
4. Feedback loop: how mistakes are caught, labelled, fixed, verified  5. Next steps with real access
   (real booking and payment APIs, shadow mode on 2 hostels, voice/photo input, per-hostel glossaries,
   approver analytics, scale to 70 hostels via per-chat queues).

## Submission checklist
[ ] GitHub repo public or reviewer added  [ ] .env.example, no keys committed  [ ] Groq key sent to reviewer separately
[ ] Bot token or BotFather steps in README  [ ] make smoke works from a fresh clone  [ ] runs/ committed
[ ] Loom link tested logged out  [ ] one-page note PDF  [ ] REVIEWER_GUIDE verified line by line
