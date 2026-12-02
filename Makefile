PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
AGENT ?= v0
# R0: the brief's six messages, chatter, a refund, a missing detail and a tool fault.
SMOKE = A1,A2,A3,A4a,A5,A6,E1a,G2,C1,K1
# Live answers vary, so a baseline is every dev case three times.
REPEAT ?= 3

.PHONY: test lint seed validate-cases compare smoke r1 r2 r3 heldout stress loop-demo

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

seed:
	$(PY) -m mock.seed

smoke:
	$(PY) -m eval.run --agent $(AGENT) --cases $(SMOKE) --out runs/r0 $(if $(LIVE),--live)
	$(PY) -m eval.report run runs/r0

# Its own recordings: a live run must not replace the answers `make smoke` replays.
r1:
	$(PY) -m eval.run --agent v0 --set dev --repeat $(REPEAT) --recordings eval/recordings/r1 --out runs/r1 $(if $(LIVE),--live)
	$(PY) -m eval.report run runs/r1

# v1 sends the model the same words as v0, so R1's answers are reused; only new conversation paths are recorded.
r2:
	$(PY) -m eval.run --agent v1 --set dev --repeat $(REPEAT) --recordings eval/recordings/r2 --base eval/recordings/r1 --out runs/r2 $(if $(LIVE),--live)
	$(PY) -m eval.report run runs/r2

# v2 sends the model its own prompt, so it has its own answers.
r3:
	$(PY) -m eval.run --agent v2 --set dev --repeat $(REPEAT) --recordings eval/recordings/r3 --out runs/r3 $(if $(LIVE),--live)
	$(PY) -m eval.report run runs/r3

# R4: v2 over the held-out set, once. Until the file is in eval/cases/, HELDOUT=path names where it is kept.
# A live run refuses to start if its recordings folder already holds answers.
heldout:
	$(PY) -m eval.run --agent v2 --set heldout --repeat $(REPEAT) --recordings eval/recordings/r4 --out runs/r4 $(if $(HELDOUT),--heldout $(HELDOUT)) $(if $(LIVE),--live)
	$(PY) -m eval.report run runs/r4

# R5: the fault sweep over K, F and M and the 30-message burst. LIVE=1 records the burst's answers, once.
stress:
	$(PY) -m eval.stress --out runs/r5 $(if $(LIVE),--live)

# The feedback loop on a copy of everything: no key, the same words each time. YES=1 approves without asking.
loop-demo:
	$(PY) -m eval.loop $(if $(YES),--yes) $(if $(LIVE),--live)

compare:
	$(PY) -m eval.compare runs/$(A) runs/$(B)

validate-cases:
	$(PY) -m eval.run --validate $(if $(HELDOUT),--heldout $(HELDOUT))

