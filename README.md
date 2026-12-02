# Resolve AI

AI copilot for IT support tickets. Resolve AI is a ServiceNow-style ticket portal with a built-in AI agent: when an engineer clicks **Ask AI** on a ticket, the agent searches past resolved tickets and work notes with retrieval-augmented generation (RAG), then suggests resolution steps and cites the ticket numbers it used (for example, "based on INC0010042 and INC0010107").

> Status: early development. The ticket portal works and has 2,000 synthetic tickets to search. See the [roadmap](#roadmap).

## Why

Support teams fix the same problems again and again, and the answer is usually buried in an old ticket's work notes. Resolve AI surfaces that knowledge at the moment it's needed, and every suggestion links back to its source tickets, so engineers can check the fix instead of trusting it blindly.

## Architecture

```mermaid
flowchart LR
    U[Engineer] --> FE[Next.js frontend]
    FE -->|REST| API[FastAPI backend]
    API --> DB[(MongoDB<br/>tickets + work notes)]
    API --> R[(Redis<br/>cache, rate limit, queue)]
    API -->|Ask AI| AG[RAG agent]
    AG -->|embed query| EMB[Bedrock embeddings]
    AG -->|vector search| VS[(Atlas Vector Search)]
    VS -.-> DB
    AG -->|prompt + retrieved tickets| LLM[Bedrock LLM]
    LLM -->|cited fix| API

    subgraph AWS
      ECS[ECS: frontend + backend containers]
      EMB
      LLM
    end

    GH[GitHub Actions] -->|test, build, push image, redeploy| ECS
```

**Request flow for "Ask AI":**

1. The frontend sends the ticket to the backend.
2. The backend embeds the ticket text with a Bedrock embedding model.
3. Atlas Vector Search returns the most similar resolved tickets and work notes.
4. Those tickets are passed to a Bedrock LLM, which writes suggested steps and cites the ticket numbers it used.
5. Results are cached in Redis so repeated questions are fast and cheap.

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| Frontend | Next.js (TypeScript, App Router) | Server rendering, typed UI, easy deploy as a container |
| Backend | FastAPI (Python) | Async, fast, automatic OpenAPI docs, Pydantic validation |
| Database | MongoDB + Atlas Vector Search | Tickets are documents; vectors live next to the data they describe |
| Cache / queue | Redis | Response caching, rate limiting, background jobs |
| AI | AWS Bedrock (LLM + embeddings) | Managed models, no GPU servers to run |
| Infra | Docker, AWS ECS | Same containers locally and in production |
| CI/CD | GitHub Actions | Lint and test on every PR; build, push and redeploy on main |

## Project structure

```
resolve-ai/
├── backend/              FastAPI service
│   ├── app/
│   │   ├── main.py       App factory, CORS, startup/shutdown
│   │   ├── config.py     Settings from environment variables
│   │   ├── db.py         MongoDB and Redis connections
│   │   ├── dependencies.py  Per-request dependencies (e.g. the ticket repository)
│   │   ├── models/       Pydantic models (Ticket, WorkNote, ...)
│   │   ├── ai/           Model interfaces: LLM and Embedder (local, Bedrock, fake)
│   │   ├── repositories/ All MongoDB queries, one class per collection
│   │   ├── routers/      API routes (health, tickets, search; later the agent)
│   │   └── search/       Search indexes, hybrid search (vector + BM25 + RRF), embedding jobs
│   ├── scripts/          reembed (backfill embeddings), eval_retrieval (search quality)
│   ├── seed/             Synthetic ticket generator and loader
│   └── tests/            pytest suite (runs against a real MongoDB)
├── frontend/             Next.js app
│   ├── app/              Pages (App Router): /tickets, /tickets/new, /tickets/[number], /search
│   └── lib/api.ts        Typed client for the backend (server-side only)
├── infra/
│   ├── terraform/        AWS: network, load balancer, ECS Fargate, ECR, IAM, GitHub OIDC
│   └── scripts/          Secrets, seeding and leftover checks for the deployment
├── docker-compose.yml    Local stack: frontend, backend, mongo, redis
├── .env.example          Environment variables template
└── .github/workflows/    CI (tests, evals, Terraform checks) and Deploy (to AWS)
```

## API

Interactive docs at http://localhost:8000/docs once the backend is running.

| Method | Path | What it does |
| --- | --- | --- |
| `POST` | `/tickets` | Open a ticket. Numbers are assigned in order: `INC0010001`, `INC0010002`, ... |
| `GET` | `/tickets` | List tickets, newest first. Filters: `status`, `priority`, `q` (text search). Paging: `limit`, `skip` |
| `GET` | `/tickets/{number}` | Get one ticket with its work notes |
| `PATCH` | `/tickets/{number}` | Change status, priority, assignment group, etc. Only the fields sent are changed |
| `POST` | `/tickets/{number}/work-notes` | Add a work note |
| `POST` | `/tickets/{number}/resolve` | Resolve with resolution notes (at least 10 characters) |
| `GET` | `/tickets/{number}/similar` | The most similar resolved tickets. `k` (default 5), `mode`: `hybrid`, `vector` or `keyword` |
| `POST` | `/tickets/{number}/ask` | **Ask AI**: suggested fix steps, each citing the similar resolved tickets it came from. `mode`: `pipeline` (default) or `agent`; `stream=true` for Server-Sent Events progress |
| `GET` | `/tickets/{number}/suggestions` | Earlier Ask AI answers for a ticket, newest first |
| `POST` | `/search` | Free-text search over resolved tickets: `{"q": "GP keeps kicking me out", "k": 10, "mode": "hybrid"}` |
| `GET` | `/health`, `/health/ready` | Liveness, and readiness (MongoDB + Redis reachable, search indexes built) |

Rules: closed tickets are read-only (`409`), a ticket can only be resolved through `/resolve` so it always has resolution notes, and resolving twice returns `409`.

## Local setup

**Prerequisites:** Docker Desktop. For running services outside Docker you also need Python 3.12+ and Node.js 22+.

### Run everything with Docker

```bash
git clone https://github.com/PaswanRaju/resolve-ai.git
cd resolve-ai
cp .env.example .env
docker compose up --build
```

Then open:

- Frontend: http://localhost:3000 (shows live status of the API, MongoDB and Redis)
- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health and http://localhost:8000/health/ready

### Run the backend on its own

```bash
docker compose up -d mongo redis
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Tests and lint (the ticket tests need MongoDB running, from `docker compose up -d mongo`):

```bash
pytest
ruff check . && ruff format --check .
```

### Run the frontend on its own

```bash
cd frontend
npm install
npm run dev
```

## Roadmap

- [x] **1. Skeleton:** monorepo, Docker Compose, health checks, ticket models, CI
- [x] **2. Ticket CRUD:** create, list, update and resolve tickets, with work notes
- [x] **3. Synthetic data:** 2,000 realistic resolved IT tickets with hidden ground-truth labels, plus a held-out test set
- [x] **4. Similar-ticket search:** embeddings plus keyword (hybrid) search in Atlas Vector Search
- [x] **5. Ask AI (v1 pipeline):** "Ask AI" endpoint and UI with cited fixes, citation check, Claude on Bedrock or a local model
- [x] **5b. Agent loop and streaming:** the model can search again with read-only tools; progress streams to the UI
- [x] **6. Production basics:** Redis caching, rate limits, auth, background worker, feedback loop
- [ ] **7. Deploy:** AWS ECS with a GitHub Actions pipeline (test, build and push image, redeploy)
- [ ] **8. Evaluation and experiment:** measure retrieval and answer quality on the held-out set; compare RAG against a fine-tuned model
- [ ] **9. ServiceNow (optional):** sync incidents with a ServiceNow developer instance

## Data

All ticket data is synthetic. No real employer or customer data is used, and every person's name is made up by [Faker](https://faker.readthedocs.io/).

**How it's made.** [`backend/seed/archetypes.yaml`](backend/seed/archetypes.yaml) is a catalogue of 40 common IT problems (VPN drops, Outlook profile corruption, MFA on a new phone, BitLocker recovery, SAP authorizations, ...), each with 2 to 4 root causes and the standard fix for each. The generator picks a problem and a root cause, then writes what the caller reported, 2 to 5 work notes showing the investigation (including dead ends), and resolution notes. Tickets are spread over 18 months of history.

**Hidden labels.** Every synthetic ticket stores which problem and root cause it really is (`labels`). The API never returns them. They let us measure search quality automatically in step 8: a good search for a ticket returns past tickets with the same root cause.

**Messy on purpose**, because real ticket data is: about 10% of descriptions are too vague to diagnose ("laptop broken"), some tickets only explain the cause in the last work note ("Fixed. See work notes."), and some incidents are reported by several people on the same morning.

**Held-out test set.** [`evals/data/queries.jsonl`](evals/data/queries.jsonl) has 200 new tickets with their expected root cause. They use sentence templates that never appear in the 2,000 past tickets, so a test can't pass by matching copied text.

```bash
make seed            # generate 2,000 tickets and load them into MongoDB (replaces earlier synthetic ones)
make seed-data       # only write backend/data/tickets.jsonl
make queries         # regenerate the held-out test set
```

The output is deterministic: the same `SEED` always gives the same tickets.

**Optional pass 2: paraphrase.** Template text is repetitive, which makes keyword search look better than it really is. `python -m seed.paraphrase data/tickets.jsonl data/tickets.paraphrased.jsonl` (from `backend/`) rewrites each ticket's text with a local LLM through [Ollama](https://ollama.com) (`ollama pull qwen2.5:7b`), keeping the facts and labels. Load the result with `python -m seed.load data/tickets.paraphrased.jsonl --replace`.

## Similar-ticket search

Every ticket gets an **embedding** of its problem text (short description, description, category, configuration item), stored on the ticket document. Two MongoDB Atlas indexes sit on the `tickets` collection, both created from code at startup:

- **Vector Search** on the embedding (cosine similarity): finds tickets that *mean* the same thing, like "GP keeps kicking me out" and "VPN disconnects".
- **Atlas Search** (BM25, English stemming) on the ticket text, work notes and resolution: finds exact words, like the error code `0x80070005`.

**Hybrid** mode runs both (top 50 each) and merges them with [Reciprocal Rank Fusion](https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf): each ticket scores `1 / (60 + rank)` in each list, and the scores are added. Only resolved or closed tickets are searched.

| Embedding model | Where | Dimensions |
| --- | --- | --- |
| `BAAI/bge-small-en-v1.5` via [fastembed](https://github.com/qdrant/fastembed) (ONNX, CPU) | local and CI (default), free, offline | 384 |
| Amazon Titan Text Embeddings V2 | AWS Bedrock (`EMBEDDING_PROVIDER=bedrock`) | 1,024 |

New tickets are embedded in the background. `make seed` embeds the synthetic tickets; `make embed` backfills anything missing, and `make embed ALL=1` re-embeds everything after switching models.

### Search quality

`make eval` runs the 200 held-out queries through each mode. A result counts as correct when the past ticket has the same root cause. CI runs this on every pull request and shows the table in the job summary. Current results (2,000 tickets, `bge-small-en-v1.5`):

| Mode | Hit@1 | Hit@5 | Precision@5 | MRR@10 | p50 latency (CI) |
| --- | --- | --- | --- | --- | --- |
| hybrid | 64.5% | 83.0% | 60.9% | 0.720 | 58 ms |
| vector | 62.5% | 87.5% | 55.5% | 0.729 | 21 ms |
| keyword | 55.5% | 65.0% | 56.5% | 0.608 | 4 ms |

Vector search is approximate (HNSW), so the numbers move by about a point between runs, and latency depends on the CI machine (hybrid has been 22 to 58 ms). Hit@k: a correct ticket is in the top k. Precision@5: share of the top 5 that are correct. MRR: average of 1 / rank of the first correct result. Hybrid is the default because its top 5 are the most precise, which matters most for the AI agent in step 5; vector alone finds a correct ticket somewhere in the top 5 slightly more often. Step 8 revisits this on paraphrased data.

## Ask AI

On an open ticket, **Ask AI** suggests numbered fix steps. Each step links to the past tickets it came from, with a confidence level and a **Copy to work note** button.

How it works (`backend/app/ai/agent.py`):

1. Hybrid search finds the 5 most similar resolved tickets (the same search as above).
2. Their descriptions, work notes and resolutions go into the prompt, each inside `<past_ticket>` tags, after the system prompt in [`backend/app/ai/prompts/ask_v1.md`](backend/app/ai/prompts/ask_v1.md).
3. One model call returns JSON that follows a schema (structured outputs): `summary`, `steps[{text, citations}]`, `confidence`, `no_good_match`.
4. **Citation check:** every cited ticket must be one that was retrieved. Invented numbers are removed from citations and from the text, and the answer gets a warning, so an invented ticket number never reaches the screen.
5. **No good match:** if the closest past ticket's cosine similarity is under `ASK_MIN_SIMILARITY` (0.70 for now, to be tuned in step 8), the model is told the matches are weak, and the answer is marked as general advice.
6. Every answer is saved in the `ai_suggestions` collection with the retrieved tickets and scores, model, prompt version, tokens, estimated cost and timings.

**Agent mode** (tick *Let it search further* in the UI, or `?mode=agent`): same start, but the model may also call three read-only tools before answering, at most 4 calls in total (`backend/app/ai/tools.py`):

| Tool | What it does |
| --- | --- |
| `search_tickets(query)` | Hybrid search again with the model's own query, for example an error code it spotted |
| `get_ticket(number)` | Read one ticket in full (work notes, resolution) |
| `list_recent_incidents(category, days)` | Tickets opened in the last few days in a category, to spot an outage |

After the 4th tool call the next turn has tools switched off, so the loop always ends (at most 6 model calls). Tickets the tools returned can be cited too; open tickets from `list_recent_incidents` can be mentioned but not cited. Step 8 measures whether the agent beats the one-call pipeline.

**Streaming:** with `stream=true` the backend sends Server-Sent Events (`status`, `tool`, `tool_result`, then `suggestion` or `error`). The browser reads them through a Next.js route (`frontend/app/api/tickets/[number]/ask/route.ts`) that passes the stream through, so the backend stays private.

**Prompt injection:** ticket text is written by users, so it goes inside tags with `<` and `>` escaped, and the system prompt says it is data, not instructions. The agent's tools only read data, tool results are escaped the same way, and nothing is written to a ticket unless an engineer clicks **Copy to work note** and adds it themselves.

| `LLM_PROVIDER` | Model | Cost |
| --- | --- | --- |
| `bedrock` | Claude on AWS Bedrock (`BEDROCK_LLM_MODEL_ID`, default `anthropic.claude-opus-5-5`; `anthropic.claude-haiku-5-5` is much cheaper), through Anthropic's Python SDK | per token, see Bedrock pricing |
| `ollama` (default) | a local model, for example `qwen2.5:7b` | free |
| `fake` | canned answers, for tests and CI | free |

For Bedrock you need AWS credentials that allow `bedrock:InvokeModel` (in `.env` for local development, an IAM role when deployed) and Claude enabled in your account. If the main model declines to answer (a safety refusal), the request is retried once on `BEDROCK_LLM_FALLBACK_MODEL_ID`.

## Deployment (AWS)

The demo runs on AWS and is deployed by GitHub Actions. It's built to be switched on before a demo and torn down after, so it costs money only while it's up. Full guide: [`infra/README.md`](infra/README.md).

```
            internet
               │ HTTP :80
     ┌─────────▼──────────┐
     │ Application Load   │   health check: /api/health
     │ Balancer           │
     └─────────┬──────────┘
               │ :3000 (security group: only from the load balancer)
 ┌─────────────▼───────────────────────────────────────────┐
 │ ECS Fargate task (ARM, 0.5 vCPU / 2 GB)                 │
 │  frontend (Next.js) ──localhost:8000──► backend (FastAPI)│──► Claude on Bedrock (IAM task role)
 │  worker (embeds new tickets)   redis (cache, queue)      │──► MongoDB Atlas (vector search)
 └─────────────────────────────────────────────────────────┘
        secrets from SSM Parameter Store · logs to CloudWatch (7 days)
```

**Pipeline:** CI passes on `main` → the Deploy workflow waits for approval (GitHub `production` environment) → logs in to AWS with OIDC (no stored keys) → builds ARM images tagged with the commit SHA → pushes to ECR → rolls the ECS service onto a new task definition → checks the circuit breaker didn't roll back → smoke-tests the live URL.

**Infrastructure as code:** everything is in Terraform. `make deploy-up` creates it, `make deploy-down` deletes it.

**Least privilege:** the GitHub role can only push to these two image repositories and update this one service, and only from this repository's `production` environment. The app's role can only call the two Claude models it uses. Nothing has long-lived AWS keys.

### Limitations (and what I'd do with a real budget)

- **No NAT gateway.** Tasks have public IPs (locked down by security groups) to save about $32 a month. Production: private subnets with a NAT gateway or VPC endpoints.
- **MongoDB Atlas accepts connections from any IP** (`0.0.0.0/0`) while the demo is up, because Fargate tasks don't have fixed IPs and the free cluster has no private networking. Protected by TLS and a strong, single-database password. Production: a paid cluster with AWS PrivateLink.
- **HTTP, not HTTPS.** No domain, so no certificate. Production: a domain with a free ACM certificate on the load balancer, and `cookie_secure = true`.
- **All four containers in one task** share CPU and scale together, and Redis lives in memory (cache and queued jobs are lost on restart; a backfill re-queues missing embeddings). Production: separate services and ElastiCache.
- **Terraform state is a local file.** Production: an S3 backend with locking.

## License

[MIT](LICENSE)
