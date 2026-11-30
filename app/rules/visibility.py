import uuid

from sqlalchemy import Select, false, or_, select
from sqlalchemy.orm import Session, selectinload

from app.auth import CurrentUser, Role
from app.db.models import PriorAuthRequest, RequestProcedure
from app.errors import NotFound


def visible_requests_query(current_user: CurrentUser) -> Select[tuple[PriorAuthRequest]]:
    """Every read of prior_auth_requests goes through this, so one place decides who sees what."""
    query = select(PriorAuthRequest).options(
        selectinload(PriorAuthRequest.procedures).selectinload(RequestProcedure.denial_reason),
        selectinload(PriorAuthRequest.practice),
    )
    # `col == None` compiles to IS NULL and would match unassigned rows, so a missing id sees nothing.
    match current_user.role:
        case Role.member if current_user.member_id is not None:
            return query.where(PriorAuthRequest.member_id == current_user.member_id)
        case Role.office if current_user.practice_id is not None:
            return query.where(PriorAuthRequest.practice_id == current_user.practice_id)
        case Role.reviewer if current_user.reviewer_id is not None:
            return query.where(
                or_(
                    PriorAuthRequest.assigned_reviewer_id == current_user.reviewer_id,
                    PriorAuthRequest.decided_by_reviewer_id == current_user.reviewer_id,
                )
            )
        case Role.admin:
            return query
        case _:
            return query.where(false())  # unknown role or missing id sees nothing


def get_visible_request(
    db: Session, current_user: CurrentUser, request_id: uuid.UUID
) -> PriorAuthRequest:
    found = db.scalars(
        visible_requests_query(current_user).where(PriorAuthRequest.id == request_id)
    ).first()
    if found is None:  # missing and invisible look identical: no existence leak
        raise NotFound("Request not found.")
    return found
