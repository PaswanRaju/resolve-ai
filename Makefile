# Shortcuts. Run from the repo root with the backend virtualenv active
# (see "Run the backend on its own" in the README) and MongoDB running (docker compose up -d mongo).

N ?= 2000
SEED ?= 42

.PHONY: seed seed-data queries test lint

## Generate N synthetic tickets and load them into MongoDB (replaces earlier synthetic tickets)
seed: seed-data
	cd backend && python -m seed.load data/tickets.jsonl --replace

## Only generate the JSONL file (backend/data/tickets.jsonl), without touching the database
seed-data:
	cd backend && python -m seed.generate --n $(N) --seed $(SEED) --out data/tickets.jsonl

## Regenerate the committed held-out test set (evals/data/queries.jsonl)
queries:
	cd backend && python -m seed.generate --n 0 --seed $(SEED) --out data/empty.jsonl \
		--queries 200 --queries-out ../evals/data/queries.jsonl

test:
	cd backend && pytest -q

lint:
	cd backend && ruff check . && ruff format --check .
