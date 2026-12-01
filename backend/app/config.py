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

    # Text generation model. "ollama" (local, free) or "fake" (tests). Bedrock comes in step 5.
    llm_provider: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
