"""Route guards.

Every route that needs a login declares `user: CurrentUser` (any logged-in user) or
`user: Annotated[AuthUser, Depends(require_role(Role.ENGINEER, Role.ADMIN))]`. FastAPI runs
these before the route, so a route body never runs for someone who isn't allowed.

401 means "we don't know who you are" (no token, bad or expired token).
403 means "we know who you are, and you're not allowed".
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.tokens import TokenError, TokenSigner
from app.models.user import Role

# auto_error=False: we raise our own 401 with a clear message instead of FastAPI's 403.
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthUser:
    """Who is calling, read from the token. No database lookup needed."""

    username: str
    role: Role

    @property
    def is_staff(self) -> bool:
        return self.role in (Role.ENGINEER, Role.ADMIN)


def get_signer(request: Request) -> TokenSigner:
    return request.app.state.signer


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthUser:
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Not logged in",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        username, role = get_signer(request).read(credentials.credentials)
    except TokenError:
        unauthorized.detail = "Login expired or invalid"
        raise unauthorized from None
    user = AuthUser(username=username, role=role)
    request.state.user = user  # so the request log line can say who it was
    return user


CurrentUser = Annotated[AuthUser, Depends(get_current_user)]


def require_role(*roles: Role):
    allowed = set(roles)

    def check(user: CurrentUser) -> AuthUser:
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed for your role")
        return user

    return check


Staff = Annotated[AuthUser, Depends(require_role(Role.ENGINEER, Role.ADMIN))]
Admin = Annotated[AuthUser, Depends(require_role(Role.ADMIN))]
