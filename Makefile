# Shortcuts for common tasks. Run `make help` to list them.
# Works on macOS/Linux, and on Windows inside WSL or Git Bash.

PYTHON ?= python3
VENV   ?= .venv
BIN     = $(VENV)/bin

.DEFAULT_GOAL := help
.PHONY: help install lint format

help: ## List the available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-8s %s\n", $$1, $$2}'

install: ## Create .venv and install the pinned Python tools
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -r requirements-dev.txt

lint: ## Check code style and common bugs
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format: ## Fix code style automatically
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

