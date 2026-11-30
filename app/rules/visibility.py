from sqlalchemy import Select, false, or_, select
from sqlalchemy.orm import selectinload

from app.auth import CurrentUser, Role
from app.db.models import PriorAuthRequest, RequestProcedure


def visible_requests_query(current_user: CurrentUser) -> Select[tuple[PriorAuthRequest]]:
    """Every read of prior_auth_requests starts from this query, so one place decides who
    sees what. Builds the query only; services run it."""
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
