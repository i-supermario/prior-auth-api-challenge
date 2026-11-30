import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.routing import route_template
from app.api.schemas.common import error_responses
from app.api.schemas.reviewer import DecisionIn, ReviewerRequestOut
from app.auth import CurrentUser, Role, require_role
from app.clock import get_now
from app.db.models import PriorAuthRequest
from app.db.session import get_db
from app.domain import review
from app.domain.audit import log_phi_access
from app.domain.visibility import get_visible_request, visible_requests_query

router = APIRouter(prefix="/v1/reviewer", tags=["reviewer"])
reviewer_only = require_role(Role.reviewer)


def to_reviewer_out(found: PriorAuthRequest) -> ReviewerRequestOut:
    return ReviewerRequestOut.model_validate(found, from_attributes=True)


@router.get(
    "/queue",
    response_model=list[ReviewerRequestOut],
    summary="List unclaimed requests",
    description="Submitted requests waiting for a reviewer, excluding patients the reviewer treats.",
    responses=error_responses(401, 403, 422),
)
def queue(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
) -> list[ReviewerRequestOut]:
    rows = review.list_queue(db, current_user.reviewer_id, limit, offset)
    log_phi_access(
        db, current_user, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    out = [to_reviewer_out(r) for r in rows]  # before commit: commit expires the loaded rows
    db.commit()
    return out


@router.post(
    "/requests/{request_id}/claim",
    response_model=ReviewerRequestOut,
    summary="Claim a request",
    description="Moves the request to `in_review` and assigns it to the caller. Only one reviewer can win.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def claim_request(
    request_id: uuid.UUID,
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> ReviewerRequestOut:
    found = review.claim(db, current_user, request_id, now)
    out = to_reviewer_out(found)  # before commit: commit expires the loaded rows
    db.commit()
    return out


@router.post(
    "/requests/{request_id}/decision",
    response_model=ReviewerRequestOut,
    summary="Decide a request",
    description="One decision per procedure. The request becomes `approved`, `denied` or `partially_approved` and is final.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def decide_request(
    request_id: uuid.UUID,
    body: DecisionIn,
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> ReviewerRequestOut:
    found = review.decide(db, current_user, request_id, body, now)
    out = to_reviewer_out(found)  # before commit: commit expires the loaded rows
    db.commit()
    return out


@router.get(
    "/requests",
    response_model=list[ReviewerRequestOut],
    summary="List your requests",
    description="Requests assigned to, or decided by, the caller. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
) -> list[ReviewerRequestOut]:
    rows = db.scalars(
        visible_requests_query(current_user)
        .order_by(PriorAuthRequest.submitted_at.desc(), PriorAuthRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    log_phi_access(
        db, current_user, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    out = [to_reviewer_out(r) for r in rows]  # before commit: commit expires the loaded rows
    db.commit()
    return out


@router.get(
    "/requests/{request_id}",
    response_model=ReviewerRequestOut,
    summary="Get one request",
    description="Returns 404 for a request the caller has not been assigned.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
) -> ReviewerRequestOut:
    found = get_visible_request(db, current_user, request_id)
    log_phi_access(db, current_user, route_template(request), request.state.request_id, [found.id])
    out = to_reviewer_out(found)  # before commit: commit expires the loaded rows
    db.commit()
    return out
