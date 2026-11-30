import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routing import route_template
from app.api.schemas.admin import (
    AdminRequestOut,
    AuditEventOut,
    ReassignmentIn,
    ReviewerWorkloadOut,
    SubmissionAttemptOut,
)
from app.api.schemas.common import error_responses
from app.auth import CurrentUser, Role, require_role
from app.clock import get_now
from app.db.models import AuditEvent, PriorAuthRequest
from app.db.session import get_db
from app.domain import admin
from app.domain.audit import log_phi_access
from app.domain.visibility import get_visible_request, visible_requests_query

router = APIRouter(prefix="/v1/admin", tags=["admin"])
admin_only = require_role(Role.admin)

Status = Literal["submitted", "in_review", "approved", "denied", "partially_approved"]


def to_admin_out(found: PriorAuthRequest) -> AdminRequestOut:
    return AdminRequestOut.model_validate(found, from_attributes=True)


@router.get(
    "/requests",
    response_model=list[AdminRequestOut],
    summary="Search all requests",
    description="Filter by status, practice, reviewer or member. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    request: Request,
    status: Status | None = None,
    practice_id: str | None = None,
    reviewer_id: str | None = None,
    member_id: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[AdminRequestOut]:
    query = visible_requests_query(current_user)
    if status is not None:
        query = query.where(PriorAuthRequest.status == status)
    if practice_id is not None:
        query = query.where(PriorAuthRequest.practice_id == practice_id)
    if reviewer_id is not None:
        query = query.where(PriorAuthRequest.assigned_reviewer_id == reviewer_id)
    if member_id is not None:
        query = query.where(PriorAuthRequest.member_id == member_id)
    rows = db.scalars(
        query.order_by(PriorAuthRequest.submitted_at.desc(), PriorAuthRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    out = [to_admin_out(r) for r in rows]  # before commit: commit expires the loaded rows
    log_phi_access(
        db, current_user, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    db.commit()
    return out


@router.get(
    "/requests/{request_id}",
    response_model=AdminRequestOut,
    summary="Get one request",
    description="Any request, with assignment and submitter details.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
) -> AdminRequestOut:
    found = get_visible_request(db, current_user, request_id)
    out = to_admin_out(found)
    log_phi_access(db, current_user, route_template(request), request.state.request_id, [found.id])
    db.commit()
    return out


@router.post(
    "/requests/{request_id}/reassign",
    response_model=AdminRequestOut,
    summary="Reassign a request",
    description="Only for `submitted` or `in_review` requests. A reason is required and recorded in the audit trail.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def reassign_request(
    request_id: uuid.UUID,
    body: ReassignmentIn,
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> AdminRequestOut:
    found = admin.reassign(db, current_user, request_id, body.reviewer_id, body.reason, now)
    out = to_admin_out(found)
    db.commit()
    return out


@router.get(
    "/requests/{request_id}/audit",
    response_model=list[AuditEventOut],
    summary="Audit trail for a request",
    description="Every state change, oldest first.",
    responses=error_responses(401, 403, 404, 422),
)
def audit_trail(
    request_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[AuditEventOut]:
    get_visible_request(db, current_user, request_id)  # 404 for an unknown request
    events = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.request_id == request_id)
        .order_by(AuditEvent.occurred_at, AuditEvent.id)
    ).all()
    out = [AuditEventOut.model_validate(e, from_attributes=True) for e in events]
    log_phi_access(
        db, current_user, route_template(request), request.state.request_id, [request_id]
    )
    db.commit()
    return out


@router.get(
    "/submission-attempts",
    response_model=list[SubmissionAttemptOut],
    summary="Find submission attempts",
    description="Accepted and rejected submissions with their payload and errors. Look one up by the `request_id` an office quotes.",
    responses=error_responses(401, 403, 422),
)
def submission_attempts(
    request: Request,
    http_request_id: str | None = None,
    practice_id: str | None = None,
    user_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(50, ge=1, le=200),
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[SubmissionAttemptOut]:
    rows = admin.search_submission_attempts(
        db, http_request_id, practice_id, user_id, since, until, limit
    )
    out = [SubmissionAttemptOut.model_validate(a, from_attributes=True) for a in rows]
    log_phi_access(
        db,
        current_user,
        route_template(request),
        request.state.request_id,
        request_ids=[a.prior_auth_request_id for a in rows if a.prior_auth_request_id is not None],
        attempt_ids=[a.id for a in rows],
    )
    db.commit()
    return out


# No PHI here (reviewer names and counts only), so no phi_access_log row.
@router.get(
    "/reviewers/workload",
    response_model=list[ReviewerWorkloadOut],
    summary="Reviewer workload",
    description="Open requests per reviewer.",
    responses=error_responses(401, 403),
)
def reviewer_workload(
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[ReviewerWorkloadOut]:
    return [
        ReviewerWorkloadOut(reviewer_id=r.id, name=r.name, open_requests=n)
        for r, n in admin.reviewer_workload(db)
    ]
