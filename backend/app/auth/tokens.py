"""Login tokens: JSON Web Tokens (JWT), signed with HMAC-SHA256.

A JWT is three base64 parts: header.payload.signature. The payload is readable by anyone (it is
not encrypted), so it holds only what isn't secret: who the user is, their role, and when the
token expires. The signature proves our server made it: changing one character of the payload
breaks it, and only someone with JWT_SECRET can make a new one.

Why a token instead of a server-side session? The backend doesn't have to look anything up to
know who's calling, so it stays stateless and any number of backend containers can check it.
The trade-off: a token can't be taken back before it expires, which is why it lasts 8 hours,
not weeks. (A real product would add a deny-list in Redis for "log out everywhere".)
"""

import secrets
from datetime import UTC, datetime, timedelta

import jwt

from app.models.user import Role

ALGORITHM = "HS256"
ISSUER = "resolve-ai"


class TokenError(Exception):
    pass


class TokenSigner:
    def __init__(self, secret: str, ttl_minutes: int) -> None:
        # No secret configured: a random one, so tokens stop working when the app restarts.
        self._secret = secret or secrets.token_urlsafe(32)
        self.generated_secret = not secret
        self.ttl = timedelta(minutes=ttl_minutes)

    def issue(self, username: str, role: Role, now: datetime | None = None) -> str:
        now = now or datetime.now(UTC)
        claims = {
            "sub": username,  # "subject": who the token is about
            "role": role.value,
            "iat": now,  # issued at
            "exp": now + self.ttl,  # expires
            "iss": ISSUER,
        }
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def read(self, token: str) -> tuple[str, Role]:
        """Check the signature, expiry and issuer; return (username, role)."""
        try:
            # algorithms=[...] is important: without it, a token could claim "alg: none".
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                options={"require": ["sub", "role", "exp", "iat", "iss"]},
            )
            return claims["sub"], Role(claims["role"])
        except (jwt.InvalidTokenError, ValueError) as exc:
            raise TokenError(str(exc)) from exc
