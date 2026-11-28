PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
STUBS = smoke r1 r2 r3 heldout stress compare validate-cases loop-demo

.PHONY: test lint seed $(STUBS)

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

seed:
	$(PY) -m mock.seed

$(STUBS):
	@echo "make $@: not built yet (see TASKS.md)"; exit 1
