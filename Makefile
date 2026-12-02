# One entry point for common tasks. Run `make help` to list targets.
# Recipes are kept to plain commands so they work from cmd, PowerShell or bash.

COMPOSE = docker compose -f infra/docker-compose.yml
ALEMBIC = uv run alembic -c packages/db/alembic.ini

.PHONY: help install lint format typecheck test check up down db-up db-down db-shell migrate migration seed backfill news briefing capture schedule stream live watch

help:
	@echo "install    Install Python (uv) and web (pnpm) dependencies"
	@echo "lint       Lint and check formatting (ruff)"
	@echo "format     Auto-fix lint issues and format code (ruff)"
	@echo "typecheck  Static type check (mypy, strict)"
	@echo "test       Run unit tests (pytest)"
	@echo "check      lint + typecheck + test (what CI runs)"
	@echo "up / down  Start / stop the full stack (docker compose)"
	@echo "db-up      Start Postgres and wait until it is healthy"
	@echo "db-down    Stop Postgres (data is kept in the pgdata volume)"
	@echo "db-shell   Open a psql prompt inside the database container"
	@echo "migrate    Apply database migrations (alembic upgrade head)"
	@echo "migration  Generate a migration from model changes: make migration m=\"message\""
	@echo "seed       Apply migrations, then add the default watchlist (idempotent)"
	@echo "backfill   Store the last 45 days of daily closes (safe to re-run)"
	@echo "news       Store headlines from the last 24h for every instrument (free RSS)"
	@echo "briefing   Build and store last night's data-only briefing (night=YYYY-MM-DD optional)"
	@echo "capture    Fetch and store the latest price of every watchlist instrument once"
	@echo "schedule   Capture on a loop, only during the sleep window (real mode)"
	@echo "stream     Capture on a loop all the time, paced to the free-tier budget"
	@echo "live       Stream live prices over WebSockets (crypto via Binance; stocks via Finnhub)"
	@echo "watch      Show the latest stored prices live (0 API calls)"

install:
	uv sync --all-packages
	pnpm install

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run mypy

test:
	uv run pytest

check: lint typecheck test

up:
	$(COMPOSE) up --build -d

down:
	$(COMPOSE) down

db-up:
	$(COMPOSE) up -d --wait db

db-down:
	$(COMPOSE) down

db-shell:
	$(COMPOSE) exec db psql -U marketsentry -d marketsentry

migrate:
	$(ALEMBIC) upgrade head

migration:
	$(ALEMBIC) revision --autogenerate -m "$(m)"

seed: migrate
	uv run python -m worker.seed

backfill:
	uv run python -m worker.jobs.backfill

news:
	uv run python -m worker.jobs.news_capture

briefing:
	uv run python -m worker.jobs.morning_briefing $(if $(night),--night $(night),)

capture:
	uv run python -m worker.jobs.overnight_capture

schedule:
	uv run python -m worker.scheduler

stream:
	uv run python -m worker.scheduler --always

watch:
	uv run python -m worker.watch

live:
	uv run python -m worker.jobs.live_stream
