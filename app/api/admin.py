"""HTTP routes for operations admins. Business rules live in app/services."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Row

from app.auth import admin_only
from app.db.models import AuditEvent, PriorAuthRequest, SubmissionAttempt
from app.schemas.admin import (
    AdminRequestOut,
    AuditEventOut,
    ReassignmentIn,
    RequestSearch,
    ReviewerWorkloadOut,
    SubmissionAttemptOut,
    SubmissionAttemptSearch,
)
from app.schemas.common import error_responses
from app.services.admin import AdminServiceDep
from app.services.request_reads import RequestReadServiceDep

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(admin_only)])


@router.get(
    "/requests",
    response_model=list[AdminRequestOut],
    summary="Search all requests",
    description="Filter by status, practice, reviewer or member. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    service: RequestReadServiceDep, query: Annotated[RequestSearch, Query()]
) -> list[PriorAuthRequest]:
    return service.list_requests(**query.model_dump())


@router.get(
    "/requests/{request_id}",
    response_model=AdminRequestOut,
    summary="Get one request",
    description="Any request, with assignment and submitter details.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(service: RequestReadServiceDep, request_id: uuid.UUID) -> PriorAuthRequest:
    return service.get_request(request_id)


@router.post(
    "/requests/{request_id}/reassign",
    response_model=AdminRequestOut,
    summary="Reassign a request",
    description="Only for `submitted` or `in_review` requests. A reason is required and recorded in the audit trail.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def reassign_request(
    service: AdminServiceDep, request_id: uuid.UUID, body: ReassignmentIn
) -> PriorAuthRequest:
    return service.reassign_request(request_id, body.reviewer_id, body.reason)


@router.get(
    "/requests/{request_id}/audit",
    response_model=list[AuditEventOut],
    summary="Audit trail for a request",
    description="Every state change, oldest first.",
    responses=error_responses(401, 403, 404, 422),
)
def list_audit_events(service: AdminServiceDep, request_id: uuid.UUID) -> list[AuditEvent]:
    return service.list_audit_events(request_id)


@router.get(
    "/submission-attempts",
    response_model=list[SubmissionAttemptOut],
    summary="Find submission attempts",
    description="Accepted and rejected submissions with their payload and errors, newest first. Look one up by the `request_id` an office quotes.",
    responses=error_responses(401, 403, 422),
)
def list_submission_attempts(
    service: AdminServiceDep, query: Annotated[SubmissionAttemptSearch, Query()]
) -> list[SubmissionAttempt]:
    return service.list_submission_attempts(**query.model_dump())


@router.get(
    "/reviewers/workload",
    response_model=list[ReviewerWorkloadOut],
    summary="Reviewer workload",
    description="Open requests per reviewer, including reviewers with none.",
    responses=error_responses(401, 403),
)
def list_reviewer_workload(service: AdminServiceDep) -> list[Row]:
    return service.list_reviewer_workload()
