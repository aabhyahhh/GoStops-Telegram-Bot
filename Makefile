PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
STUBS = r2 r3 heldout stress loop-demo
AGENT ?= v0
# R0: the brief's six messages, chatter, a refund, a missing detail and a tool fault.
SMOKE = A1,A2,A3,A4a,A5,A6,E1a,G2,C1,K1
# Live answers vary, so a baseline is every dev case three times.
REPEAT ?= 3

.PHONY: test lint seed validate-cases compare smoke r1 $(STUBS)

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

compare:
	$(PY) -m eval.compare runs/$(A) runs/$(B)

validate-cases:
	$(PY) -m eval.run --validate $(if $(HELDOUT),--heldout $(HELDOUT))

$(STUBS):
	@echo "make $@: not built yet (see TASKS.md)"; exit 1
