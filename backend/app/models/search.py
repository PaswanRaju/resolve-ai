"""Request and response models for similar-ticket search."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.models.ticket import Status


class SearchMode(StrEnum):
    HYBRID = "hybrid"  # both, merged with Reciprocal Rank Fusion (the default)
    VECTOR = "vector"  # meaning only (embeddings)
    KEYWORD = "keyword"  # words only (BM25 full-text)


class SearchRequest(BaseModel):
    q: str = Field(min_length=3, max_length=2000, examples=["GP keeps kicking me out"])
    k: int = Field(default=10, ge=1, le=50)
    mode: SearchMode = SearchMode.HYBRID


class SearchHit(BaseModel):
    """A past ticket that matched, with enough to show it in a list and why it matched."""

    number: str
    short_description: str
    category: str
    configuration_item: str | None = None
    status: Status
    resolution_notes: str | None = None
    resolved_at: datetime | None = None
    score: float  # cosine score, BM25 score or RRF score, depending on the mode
    # Plain cosine similarity to the query (-1 to 1), when the vector search found it.
    # Unlike RRF scores, it means the same thing for every query, so Ask AI uses it to decide
    # whether a match is good enough.
    cosine: float | None = None
    found_by: list[SearchMode]  # which searches returned it: vector, keyword or both
    vector_rank: int | None = None  # 1 = best match in that list
    keyword_rank: int | None = None


class SearchResults(BaseModel):
    mode: SearchMode
    hits: list[SearchHit]
