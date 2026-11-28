PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)
STUBS = seed smoke r1 r2 r3 heldout stress compare validate-cases loop-demo

.PHONY: test lint $(STUBS)

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

$(STUBS):
	@echo "make $@: not built yet (see TASKS.md)"; exit 1
