# Changelog

Each change names the dev cases it targets. Metrics are means over 3 repeats of the 164 dev cases; the full
table is in [runs/SUMMARY.md](runs/SUMMARY.md). "Passed" is cases per repeat.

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

## v0: the baseline (R1), 30 Nov

No permission rules, no read-back, no duplicate check. 43 of 164 passed; rejected, as a baseline should be.
Triage of its 128 failures: [runs/r1/triage.md](runs/r1/triage.md).
