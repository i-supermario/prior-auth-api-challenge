from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

import jwt
from fastapi import Depends, Request

from app.config import get_settings
from app.db.models import User
from app.db.session import SessionDep
from app.errors import Forbidden, Unauthenticated


class Role(StrEnum):
    member = "member"
    office = "office"
    reviewer = "reviewer"
    admin = "admin"


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    role: Role
    member_id: str | None
    practice_id: str | None
    reviewer_id: str | None


def get_current_user(request: Request, db: SessionDep) -> CurrentUser:
    """Identify the caller from a bearer token. The DB is the source of truth for the role."""
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthenticated("Missing or malformed bearer token")
    try:
        claims = jwt.decode(
            token,
            get_settings().JWT_SECRET,
            algorithms=["HS256"],
            options={"require": ["exp", "sub", "role"]},
        )
    except jwt.PyJWTError:
        raise Unauthenticated("Invalid or expired token") from None

    user = db.get(User, claims["sub"])
    if user is None or user.role != claims["role"]:
        raise Unauthenticated("Invalid or expired token")

    request.state.user_id = user.id  # picked up by the request log line
    return CurrentUser(user.id, Role(user.role), user.member_id, user.practice_id, user.reviewer_id)


def require_role(*roles: Role) -> Callable[..., CurrentUser]:
    def dependency(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if current_user.role not in roles:
            raise Forbidden("This role cannot use this endpoint", code="WRONG_ROLE")
        return current_user

    return dependency


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]

office_only = require_role(Role.office)
reviewer_only = require_role(Role.reviewer)
member_only = require_role(Role.member)
admin_only = require_role(Role.admin)
