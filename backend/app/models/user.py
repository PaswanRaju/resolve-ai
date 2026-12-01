"""Users and roles.

Three roles, each allowed a bit more than the last:
  requester  opens tickets and sees only their own (an employee with a problem)
  engineer   works every ticket: notes, resolve, search, Ask AI, feedback
  admin      everything an engineer can do, plus the stats page (feedback, cost, cache)
"""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Role(StrEnum):
    REQUESTER = "requester"
    ENGINEER = "engineer"
    ADMIN = "admin"


class User(BaseModel):
    """A user as the API sees it. The password hash never leaves the repository."""

    username: str
    display_name: str
    role: Role
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds
    user: User
