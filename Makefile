# Shortcuts. Run from the repo root with the backend virtualenv active
# (see "Run the backend on its own" in the README) and MongoDB running (docker compose up -d mongo).

N ?= 2000
SEED ?= 42

.PHONY: seed seed-data queries embed eval test lint

## Generate N synthetic tickets, load them into MongoDB (replaces earlier synthetic tickets)
## and embed them for similar-ticket search
seed: seed-data
	cd backend && python -m seed.load data/tickets.jsonl --replace
	cd backend && python -m scripts.reembed

## Only generate the JSONL file (backend/data/tickets.jsonl), without touching the database
seed-data:
	cd backend && python -m seed.generate --n $(N) --seed $(SEED) --out data/tickets.jsonl

## Regenerate the committed held-out test set (evals/data/queries.jsonl)
queries:
	cd backend && python -m seed.generate --n 0 --seed $(SEED) --out data/empty.jsonl \
		--queries 200 --queries-out ../evals/data/queries.jsonl

## Embed tickets that have no vector yet and create the search indexes (ALL=1 re-embeds everything)
embed:
	cd backend && python -m scripts.reembed $(if $(ALL),--all,)

## Measure similar-ticket search on the 200 held-out queries (needs `make seed` first)
eval:
	cd backend && python -m scripts.eval_retrieval

test:
	cd backend && pytest -q

lint:
	cd backend && ruff check . && ruff format --check .
