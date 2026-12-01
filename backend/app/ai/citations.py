"""The citation check: the guard that stops invented ticket numbers reaching the screen.

The model is told to cite only the past tickets we gave it, but a language model can still
write a ticket number that looks right and doesn't exist (a "hallucination"). So after every
answer we check, in code:

  1. Every citation must be one of the tickets that were actually retrieved. Others are removed.
  2. Ticket numbers written in the summary or step text are checked the same way. An unknown
     one is replaced with "[unverified ticket]", so it can't be mistaken for a real reference.
     The ticket we're asking about may be mentioned; it's not a citation.

What was removed is returned, stored with the answer and shown as a warning. How often this
happens is an evaluation metric in step 8.
"""

import re

from app.ai.schemas import AIAnswer, AnswerStep

TICKET_NUMBER = re.compile(r"\bINC\d{7}\b")
UNVERIFIED = "[unverified ticket]"


def check_citations(
    answer: AIAnswer,
    retrieved: set[str],
    own_number: str | None = None,
    mentionable: set[str] | None = None,
) -> tuple[AIAnswer, list[str]]:
    """Return the cleaned answer and the invented numbers that were removed (in order, once).

    retrieved:   resolved tickets the model was shown; only these can be cited.
    mentionable: other tickets the model was shown (for example this week's open tickets from
                 list_recent_incidents). They may be named in the text but not cited as a fix.
    """
    removed: list[str] = []
    allowed_in_text = retrieved | (mentionable or set()) | ({own_number} if own_number else set())

    def note(number: str) -> None:
        if number not in removed:
            removed.append(number)

    def clean_text(text: str) -> str:
        def replace(match: re.Match[str]) -> str:
            if match.group(0) in allowed_in_text:
                return match.group(0)
            note(match.group(0))
            return UNVERIFIED

        return TICKET_NUMBER.sub(replace, text)

    steps = []
    for step in answer.steps:
        kept = []
        for citation in step.citations:
            number = citation.strip().upper()
            if number in retrieved:
                if number not in kept:
                    kept.append(number)
            else:
                note(citation)
        steps.append(AnswerStep(text=clean_text(step.text), citations=kept))

    cleaned = answer.model_copy(update={"summary": clean_text(answer.summary), "steps": steps})
    return cleaned, removed
