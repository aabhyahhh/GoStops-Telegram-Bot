PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
STUBS = smoke r1 r2 r3 heldout stress loop-demo

.PHONY: test lint seed validate-cases compare $(STUBS)

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

seed:
	$(PY) -m mock.seed

compare:
	$(PY) -m eval.compare runs/$(A) runs/$(B)

validate-cases:
	$(PY) -m eval.run --validate $(if $(HELDOUT),--heldout $(HELDOUT))

$(STUBS):
	@echo "make $@: not built yet (see TASKS.md)"; exit 1
