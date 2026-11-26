from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import jwt
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import User
from app.db.session import get_db
from app.errors import Forbidden, Unauthenticated


class Role(StrEnum):
    member = "member"
    provider_office = "provider_office"
    reviewer = "reviewer"
    admin = "admin"


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: Role
    member_id: str | None
    practice_id: str | None
    reviewer_id: str | None


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Identify the caller from a bearer token. The DB is the source of truth for the role."""
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthenticated("UNAUTHENTICATED", "Missing or malformed bearer token")
    try:
        claims = jwt.decode(
            token,
            get_settings().JWT_SECRET,
            algorithms=["HS256"],
            options={"require": ["exp", "sub", "role"]},
        )
    except jwt.PyJWTError:
        raise Unauthenticated("UNAUTHENTICATED", "Invalid or expired token") from None

    user = db.get(User, claims["sub"])
    if user is None or user.role != claims["role"]:
        raise Unauthenticated("UNAUTHENTICATED", "Invalid or expired token")

    request.state.user_id = user.id  # picked up by the request log line
    return Principal(user.id, Role(user.role), user.member_id, user.practice_id, user.reviewer_id)


def require_role(*roles: Role) -> Callable[..., Principal]:
    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.role not in roles:
            raise Forbidden("WRONG_ROLE", "This role cannot use this endpoint")
        return principal

    return dependency
