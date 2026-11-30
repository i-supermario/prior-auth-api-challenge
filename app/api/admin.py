"""HTTP routes for operations admins. Business rules live in app/services."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.routing import Page, get_page, get_request_context
from app.auth import CurrentUser, admin_only
from app.clock import get_now
from app.db.models import AuditEvent, PriorAuthRequest, RequestStatus, SubmissionAttempt
from app.db.session import get_db
from app.schemas.admin import (
    AdminRequestOut,
    AuditEventOut,
    ReassignmentIn,
    ReviewerWorkloadOut,
    SubmissionAttemptOut,
)
from app.schemas.common import error_responses
from app.services.admin import AdminService
from app.services.context import RequestContext
from app.services.request_reads import RequestReadService

router = APIRouter(prefix="/v1/admin", tags=["admin"])


def get_admin_service(
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
    context: RequestContext = Depends(get_request_context),
) -> AdminService:
    return AdminService(db, current_user, now, context)


def get_request_reads(
    current_user: CurrentUser = Depends(admin_only),
    db: Session = Depends(get_db),
    context: RequestContext = Depends(get_request_context),
) -> RequestReadService:
    return RequestReadService(db, current_user, context)


@router.get(
    "/requests",
    response_model=list[AdminRequestOut],
    summary="Search all requests",
    description="Filter by status, practice, reviewer or member. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    status: RequestStatus | None = None,
    practice_id: str | None = None,
    reviewer_id: str | None = None,
    member_id: str | None = None,
    page: Page = Depends(get_page),
    service: RequestReadService = Depends(get_request_reads),
) -> list[PriorAuthRequest]:
    return service.list_requests(
        status=status,
        practice_id=practice_id,
        reviewer_id=reviewer_id,
        member_id=member_id,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/requests/{request_id}",
    response_model=AdminRequestOut,
    summary="Get one request",
    description="Any request, with assignment and submitter details.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    service: RequestReadService = Depends(get_request_reads),
) -> PriorAuthRequest:
    return service.get_request(request_id)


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
    service: AdminService = Depends(get_admin_service),
) -> PriorAuthRequest:
    return service.reassign(request_id, body.reviewer_id, body.reason)


@router.get(
    "/requests/{request_id}/audit",
    response_model=list[AuditEventOut],
    summary="Audit trail for a request",
    description="Every state change, oldest first.",
    responses=error_responses(401, 403, 404, 422),
)
def audit_trail(
    request_id: uuid.UUID,
    service: AdminService = Depends(get_admin_service),
) -> list[AuditEvent]:
    return service.audit_trail(request_id)


@router.get(
    "/submission-attempts",
    response_model=list[SubmissionAttemptOut],
    summary="Find submission attempts",
    description="Accepted and rejected submissions with their payload and errors. Look one up by the `request_id` an office quotes.",
    responses=error_responses(401, 403, 422),
)
def submission_attempts(
    http_request_id: str | None = None,
    practice_id: str | None = None,
    user_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    page: Page = Depends(get_page),
    service: AdminService = Depends(get_admin_service),
) -> list[SubmissionAttempt]:
    return service.search_submission_attempts(
        http_request_id=http_request_id,
        practice_id=practice_id,
        user_id=user_id,
        since=since,
        until=until,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/reviewers/workload",
    response_model=list[ReviewerWorkloadOut],
    summary="Reviewer workload",
    description="Open requests per reviewer.",
    responses=error_responses(401, 403),
)
def reviewer_workload(
    service: AdminService = Depends(get_admin_service),
) -> list[ReviewerWorkloadOut]:
    return [
        ReviewerWorkloadOut(reviewer_id=r.id, name=r.name, open_requests=n)
        for r, n in service.reviewer_workload()
    ]
