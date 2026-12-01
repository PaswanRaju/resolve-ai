"""App settings, read from environment variables (or a .env file)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Resolve AI"
    environment: str = "local"
    mongo_uri: str = "mongodb://localhost:27017/?directConnection=true"
    mongo_db: str = "resolve_ai"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Text generation model (Ask AI, step 5). "bedrock" (Claude on AWS Bedrock), "ollama"
    # (local, free) or "fake" (tests and CI).
    llm_provider: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    # Bedrock model IDs carry an "anthropic." prefix. Cheaper option: anthropic.claude-haiku-5-5.
    bedrock_llm_model_id: str = "anthropic.claude-opus-5-5"
    # If the main model declines (a safety refusal), the request is retried once on this one.
    # Empty turns the fallback off.
    bedrock_llm_fallback_model_id: str = "anthropic.claude-opus-4-8"
    llm_effort: str = "low"  # how hard Claude thinks: low | medium | high | xhigh | max
    llm_max_tokens: int = 8000  # includes thinking tokens; the answer itself is ~600
    # Price per million tokens, for the cost estimate stored with each answer.
    # Defaults are Anthropic's list prices for Claude Opus 5.5; Bedrock sets its own (check them).
    llm_input_usd_per_mtok: float = 4.0
    llm_output_usd_per_mtok: float = 20.0

    # Ask AI: how many similar resolved tickets go into the prompt, and the cosine similarity
    # below which we say "no good match" instead of guessing. 0.70 is a starting point for
    # bge-small; step 8 tunes it on the held-out queries.
    ask_top_k: int = 5
    # "pipeline" (one model call) or "agent" (may also call read-only tools). The API and the UI
    # can choose per request; this is the default.
    ask_mode: str = "pipeline"
    agent_max_tool_calls: int = 4
    ask_min_similarity: float = 0.70

    # Embedding model (step 4). "local" (fastembed on CPU, free), "bedrock" (Titan, production)
    # or "fake" (tests). Vectors from different models can't be compared, so every ticket
    # records which model embedded it, and switching means running scripts.reembed --all.
    embedding_provider: str = "local"
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    aws_region: str = "us-east-1"
    bedrock_embedding_model_id: str = "amazon.titan-embed-text-v2:0"
    bedrock_embedding_dimensions: int = 1024

    # Create the Atlas Search and Vector Search indexes when the app starts.
    # Tests switch this off and create them once per module, because building them takes seconds.
    create_search_indexes: bool = True

    # ---- Step 6: logins, caching, rate limits, background worker

    # Signs login tokens (JWTs). Anyone who knows it can make a valid token, so in production it
    # comes from a secret store. Empty: a random one per start (logins then end on restart).
    jwt_secret: str = ""
    jwt_ttl_minutes: int = 8 * 60
    # Demo accounts, created at startup. An empty password means that account isn't created.
    # Passwords live only in .env, never in the repo.
    demo_requester_password: str = ""
    demo_engineer_password: str = ""
    demo_admin_password: str = ""
    # One-click "Log in as demo ..." buttons (POST /auth/demo/{role}), for recruiters trying
    # the public demo. Only works for accounts that exist.
    demo_login_enabled: bool = True

    # Ask AI limits per user, and a daily budget for the whole app (estimated model cost).
    ask_per_minute: int = 10
    ask_per_day: int = 100
    daily_ai_budget_usd: float = 1.0

    # How long Redis keeps cached results.
    embedding_cache_ttl_s: int = 30 * 24 * 3600
    answer_cache_ttl_s: int = 24 * 3600
    search_cache_ttl_s: int = 5 * 60

    # Background jobs (Redis Streams). After this many failed tries a job goes to the
    # dead-letter stream; a job unacknowledged for job_retry_after_ms is retried.
    # "redis": the worker container runs background jobs. "inline": the backend runs them itself
    # after the response (tests, or running the backend without a worker).
    background_jobs: str = "redis"
    job_max_attempts: int = 3
    job_retry_after_ms: int = 30_000

    # JSON logs (one object per line, easy to search in CloudWatch). False: plain text.
    log_json: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
