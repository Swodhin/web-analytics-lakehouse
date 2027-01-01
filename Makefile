# Shortcuts for common tasks. Run `make help` to list them.
# Works on macOS/Linux, and on Windows inside WSL or Git Bash.

PYTHON ?= python3
VENV   ?= .venv
BIN     = $(VENV)/bin

.DEFAULT_GOAL := help
.PHONY: help env install up down reset ps logs smoke sample bronze dbt-build spike serving ossie powerbi agent-setup chat lint format test check

help: ## List the available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-10s %s\n", $$1, $$2}'

env: ## Create .env from .env.example (only if .env does not exist yet)
	@test -f .env && echo ".env already exists, leaving it alone" || (cp .env.example .env && echo "created .env - change the passwords in it")

install: ## Create .venv and install the pinned Python tools
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -r requirements-dev.txt

up: env ## Start every service and wait until all are healthy
	docker compose up -d --wait

down: ## Stop the services (data is kept)
	docker compose down

reset: ## Stop the services AND delete all data volumes (fresh start)
	docker compose down -v

ps: ## Show service status
	docker compose ps -a

logs: ## Follow the logs of all services
	docker compose logs -f --tail=100

smoke: ## Check Airflow, Iceberg (Polaris + MinIO) and DuckLake end to end
	$(BIN)/python scripts/smoke_test.py

sample: ## Write the synthetic GA sample (Nov 2016 - Feb 2017) to data/synthetic/
	$(BIN)/python -m ingestion.synthetic.generate_ga_sessions

DATE ?= 2016-11-01
bronze: ## Load one day of the sample into the Iceberg bronze table (DATE=2016-11-01)
	$(BIN)/python -m ingestion.bronze --date $(DATE)

dbt-build: ## Build and test the dbt models (silver and gold in DuckLake), reading passwords from .env
	set -a && . ./.env && set +a && cd dbt && ../$(BIN)/dbt build --profiles-dir .

spike: ## Spike end to end: sample -> bronze (Iceberg) -> silver (DuckLake), with reruns
	scripts/e2e_bronze_silver.sh

serving: ## Copy gold into the Postgres "serving" schema for Power BI, and print the Ossie metrics
	$(BIN)/python -m semantic.publish_serving

ossie: ## Validate semantic/ga_analytics.ossie.yaml with the Apache Ossie validator
	$(BIN)/python -m semantic.validate_ossie

powerbi: ossie ## Regenerate the Power BI model (powerbi/) from the Ossie model
	$(BIN)/python -m semantic.build_powerbi

agent-setup: ## Create the AI analyst's read-only logins (database and storage)
	docker compose run --rm agent-db-reader
	docker compose run --rm agent-storage-reader

chat: ## Ask the AI analyst questions in the terminal (needs GROQ_API_KEY in .env)
	$(BIN)/python -m agent.chat

lint: ## Check code style and common bugs
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format: ## Fix code style automatically
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

test: ## Run the unit tests
	$(BIN)/python -m pytest

check: lint test ## Run everything CI runs, except the Docker smoke test
