# Common commands. Run `make help` for the list.
PY ?= python3
SA = --search-attribute AuthState=Keyword --search-attribute AtRisk=Bool \
     --search-attribute OrderId=Keyword --search-attribute PayerId=Keyword \
     --search-attribute AuthDeadline=Keyword

.PHONY: help install temporal setup worker ingest board simulate test lint reset

help:            ## Show this help
	@grep -E '^[a-z-]+:.*##' Makefile | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install:         ## Create a venv and install the package with dev tools
	$(PY) -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'

temporal:        ## Start a local Temporal dev server (UI on http://localhost:8233)
	mkdir -p .runtime && temporal server start-dev --db-filename .runtime/temporal.db $(SA)

setup:           ## Register search attributes (safe to re-run)
	prior-auth setup

worker:          ## Run every worker pool in one process
	prior-auth worker

ingest:          ## Feed the kit's EHR messages into Temporal
	prior-auth ingest

board:           ## Operator board: every case, its state and deadline risk
	prior-auth board

simulate:        ## Run all core orders in-process, no Temporal server needed
	prior-auth simulate

test:            ## Run the test suite
	$(PY) -m pytest -q

lint:            ## Lint with ruff
	ruff check src tests

reset:           ## Delete local runtime state (simulated insurer, audit logs)
	rm -rf .runtime reports
