import uuid

from sqlalchemy import Select, false, or_, select
from sqlalchemy.orm import Session, selectinload

from app.auth import Principal, Role
from app.db.models import AuthRequest
from app.errors import NotFound


def visible_requests(principal: Principal) -> Select[tuple[AuthRequest]]:
    """Every read of auth_requests goes through this, so one place decides who sees what."""
    query = select(AuthRequest).options(selectinload(AuthRequest.procedures))
    # `col == None` compiles to IS NULL and would match unassigned rows, so a missing id sees nothing.
    match principal.role:
        case Role.member if principal.member_id is not None:
            return query.where(AuthRequest.member_id == principal.member_id)
        case Role.provider_office if principal.practice_id is not None:
            return query.where(AuthRequest.practice_id == principal.practice_id)
        case Role.reviewer if principal.reviewer_id is not None:
            return query.where(
                or_(
                    AuthRequest.assigned_reviewer_id == principal.reviewer_id,
                    AuthRequest.decided_by_reviewer_id == principal.reviewer_id,
                )
            )
        case Role.admin:
            return query
        case _:
            return query.where(false())  # unknown role or missing id sees nothing


def get_visible(db: Session, principal: Principal, request_id: uuid.UUID) -> AuthRequest:
    found = db.scalars(visible_requests(principal).where(AuthRequest.id == request_id)).first()
    if found is None:  # missing and invisible look identical: no existence leak
        raise NotFound("NOT_FOUND", "Request not found.")
    return found
