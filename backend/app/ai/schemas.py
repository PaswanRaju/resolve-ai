"""The shape of an Ask AI answer, and what the API returns around it.

`AIAnswer` is what the model must produce. `ANSWER_SCHEMA` is the same thing as a JSON schema,
sent to the model with structured outputs so its reply always parses. The schema is written out
by hand (instead of generated from the Pydantic model) because structured outputs need
`additionalProperties: false` and every field listed in `required`; a test checks that the two
stay in sync.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.models.ticket import Status


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class AnswerStep(BaseModel):
    text: str
    # Past tickets this step came from. Empty means "general advice, not from history".
    citations: list[str] = Field(default_factory=list)


class AIAnswer(BaseModel):
    summary: str
    steps: list[AnswerStep]
    confidence: Confidence
    no_good_match: bool


ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "citations": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "citations"],
                "additionalProperties": False,
            },
        },
        "confidence": {"type": "string", "enum": [c.value for c in Confidence]},
        "no_good_match": {"type": "boolean"},
    },
    "required": ["summary", "steps", "confidence", "no_good_match"],
    "additionalProperties": False,
}


class AskMode(StrEnum):
    PIPELINE = "pipeline"  # one search, one model call (step 5)
    AGENT = "agent"  # the model can also call read-only tools, at most 4 times (step 5b)


class Source(BaseModel):
    """A past ticket that was put in front of the model, so the UI can show and link it."""

    number: str
    short_description: str
    status: Status
    cosine: float | None = None  # similarity to the ticket (or the agent's query), when known
    rrf_score: float | None = None
    cited: bool = False  # did at least one step cite it?
    # How it reached the model: "search" (the first search), "search_tickets" or "get_ticket"
    # (the agent's own tool calls).
    via: str = "search"


class ToolCallLog(BaseModel):
    """One tool call the agent made, for the UI and for step 8's analysis."""

    name: str
    arguments: dict[str, Any]
    result_count: int | None = None  # tickets returned, where that makes sense
    is_error: bool = False
    ms: int


class Usage(BaseModel):
    input_tokens: int
    output_tokens: int
    cost_usd: float  # estimate from the configured per-token prices


class Timings(BaseModel):
    search_ms: int
    llm_ms: int
    total_ms: int


class Rating(StrEnum):
    UP = "up"
    DOWN = "down"


class FeedbackRequest(BaseModel):
    """👍 / 👎 and "this fixed it". Sending again replaces the earlier feedback."""

    rating: Rating | None = None
    fixed_it: bool = False


class Feedback(FeedbackRequest):
    by: str
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Suggestion(BaseModel):
    """One Ask AI answer, as stored in the ai_suggestions collection and returned by the API."""

    id: str
    ticket_number: str
    answer: AIAnswer
    sources: list[Source]
    best_cosine: float | None  # similarity of the closest past ticket
    weak_match: bool  # best_cosine was under the threshold, so the model was told so
    removed_citations: list[str]  # invented ticket numbers the citation check took out
    warnings: list[str]
    model: str
    prompt_version: str
    usage: Usage
    timings: Timings
    mode: AskMode = AskMode.PIPELINE
    tool_calls: list[ToolCallLog] = Field(default_factory=list)
    llm_calls: int = 1
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # True when this answer came from the Redis answer cache instead of a new model call.
    # Never stored as true: the stored record is the original answer.
    cached: bool = False
    feedback: Feedback | None = None  # the latest 👍 / 👎 on this answer


class SuggestionList(BaseModel):
    items: list[Suggestion]
