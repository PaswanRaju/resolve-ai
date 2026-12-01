"""Logins.

POST /auth/login          username + password -> a token (JWT), valid for 8 hours
POST /auth/demo/{role}    one-click demo login (only if DEMO_LOGIN_ENABLED and that account exists)
GET  /auth/me             who the token belongs to

The Next.js server keeps the token in an httpOnly cookie and sends it to the backend as
`Authorization: Bearer <token>`. The browser never sees it.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.auth.dependencies import CurrentUser, get_signer
from app.auth.tokens import TokenSigner
from app.config import get_settings
from app.dependencies import get_rate_limiter, get_user_repo
from app.models.user import LoginRequest, Role, Token, User
from app.ratelimit import Limit, RateLimited, RateLimiter
from app.repositories.users import DEMO_USERS, UserRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

Users = Annotated[UserRepository, Depends(get_user_repo)]
Signer = Annotated[TokenSigner, Depends(get_signer)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]

# Slows down password guessing: 10 tries per minute per username.
LOGIN_LIMITS = [Limit(10, 60, "minute")]


def _token(user: User, signer: TokenSigner) -> Token:
    return Token(
        access_token=signer.issue(user.username, user.role),
        expires_in=int(signer.ttl.total_seconds()),
        user=user,
    )


@router.post("/login")
async def login(body: LoginRequest, users: Users, signer: Signer, limiter: Limiter) -> Token:
    try:
        await limiter.hit("login", body.username.lower(), LOGIN_LIMITS)
    except RateLimited as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts, try again in a minute",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except Exception as exc:  # Redis down: still allow logins (Argon2 is slow anyway)
        logger.warning("Login rate limit unavailable: %s", exc)

    user = await users.authenticate(body.username, body.password)
    if user is None:
        # Same message for "no such user" and "wrong password": don't reveal which usernames exist.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password")
    logger.info("Login", extra={"user": user.username, "role": user.role.value})
    return _token(user, signer)


@router.post("/demo/{role}")
async def demo_login(role: Role, users: Users, signer: Signer) -> Token:
    if not get_settings().demo_login_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Demo login is turned off")
    username = next(name for name, _, r, _ in DEMO_USERS if r == role)
    user = await users.get(username)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No demo {role.value} account is set up")
    return _token(user, signer)


@router.get("/me")
async def me(current: CurrentUser, users: Users) -> User:
    user = await users.get(current.username)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    return user
