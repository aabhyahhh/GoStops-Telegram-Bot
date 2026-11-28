PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
STUBS = smoke r1 r2 r3 heldout stress compare loop-demo

.PHONY: test lint seed validate-cases $(STUBS)

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

seed:
	$(PY) -m mock.seed

validate-cases:
	$(PY) -m eval.run --validate $(if $(HELDOUT),--heldout $(HELDOUT))

$(STUBS):
	@echo "make $@: not built yet (see TASKS.md)"; exit 1
