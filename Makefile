# Shortcuts. Run from the repo root with the backend virtualenv active
# (see "Run the backend on its own" in the README) and MongoDB running (docker compose up -d mongo).

N ?= 2000
SEED ?= 42

.PHONY: seed seed-data queries embed eval test lint \
	deploy-secrets deploy-up deploy-down deploy-pause deploy-resume deploy-seed deploy-url \
	deploy-leftovers deploy-nuke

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

# ---- AWS deployment (step 7). Needs the AWS CLI (logged in with `aws sso login`) and Terraform.
# Step-by-step guide: infra/README.md

TF = terraform -chdir=infra/terraform
AWS_REGION ?= us-east-1
export AWS_REGION

## Store the app's secrets in SSM Parameter Store (once; they survive deploy-down)
deploy-secrets:
	infra/scripts/put-secrets.sh

## Create (or update) everything in AWS. Then run the Deploy workflow in GitHub to ship the app.
deploy-up:
	$(TF) init -input=false
	$(TF) apply
	@echo "Next: GitHub > Actions > Deploy > Run workflow, then open $$($(TF) output -raw app_url)"

## Delete everything Terraform created (the bill drops to about $$0). Secrets in SSM are kept (free).
deploy-down:
	$(TF) destroy
	@echo "Check for leftovers with: make deploy-leftovers"

## Stop the app's task but keep the load balancer and URL (the load balancer still costs money)
deploy-pause:
	aws ecs update-service --cluster resolve-ai --service resolve-ai --desired-count 0 --query 'service.desiredCount'

## Start the task again after deploy-pause
deploy-resume:
	aws ecs update-service --cluster resolve-ai --service resolve-ai --desired-count 1 --query 'service.desiredCount'

## Load 2,000 synthetic tickets into MongoDB Atlas (once, after the first deploy)
deploy-seed:
	infra/scripts/seed.sh

## Print the demo's URL
deploy-url:
	@$(TF) output -raw app_url; echo

## List anything still tagged Project=resolve-ai
deploy-leftovers:
	infra/scripts/leftovers.sh

## deploy-down, and also delete the secrets from SSM
deploy-nuke: deploy-down
	aws ssm delete-parameters --names /resolve-ai/MONGO_URI /resolve-ai/JWT_SECRET \
		/resolve-ai/DEMO_REQUESTER_PASSWORD /resolve-ai/DEMO_ENGINEER_PASSWORD /resolve-ai/DEMO_ADMIN_PASSWORD
