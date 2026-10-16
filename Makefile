# Uses the project virtual environment when it exists, otherwise tools on PATH (as in CI).
BIN := $(if $(wildcard .venv/bin/python),.venv/bin/,)

.PHONY: install lint format types test security check

install:
	$(BIN)pip install -e ".[dev]" -e apps/tts_piper
	$(BIN)pre-commit install

lint:
	$(BIN)ruff check .

format:
	$(BIN)ruff format --check .

types:
	$(BIN)mypy packages apps

test:
	$(BIN)pytest

security:
	$(BIN)bandit -c pyproject.toml -r packages apps -q
	$(BIN)pip-audit --skip-editable

check: lint format types test security
	@echo "All checks passed."
