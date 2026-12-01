"""Feedback on Ask AI answers.

POST /suggestions/{id}/feedback   {"rating": "up" | "down" | null, "fixed_it": true | false}

Saved on the answer's record in ai_suggestions (one feedback per answer; sending again replaces
it). The admin page adds it up: helpful rate, and which past tickets' fixes get cited and liked.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.ai.schemas import Feedback, FeedbackRequest, Suggestion
from app.auth.dependencies import Staff
from app.dependencies import get_suggestion_repo
from app.repositories.suggestions import SuggestionRepository

router = APIRouter(tags=["feedback"])

Suggestions = Annotated[SuggestionRepository, Depends(get_suggestion_repo)]
SuggestionId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


@router.post("/suggestions/{suggestion_id}/feedback")
async def give_feedback(
    suggestion_id: SuggestionId, body: FeedbackRequest, user: Staff, suggestions: Suggestions
) -> Suggestion:
    feedback = Feedback(**body.model_dump(), by=user.username)
    updated = await suggestions.set_feedback(suggestion_id, feedback)
    if updated is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Answer not found")
    return updated
