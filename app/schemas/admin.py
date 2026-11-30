import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.db.models import RequestStatus
from app.schemas.common import PageQuery
from app.schemas.reviewer import ReviewerRequestOut


# Admins see everything a reviewer sees plus who submitted, who decided, and when it was assigned.
class AdminRequestOut(ReviewerRequestOut):
    decided_by_reviewer_id: str | None
    submitted_by_user_id: str
    assigned_at: datetime | None


class ReassignmentIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {"reviewer_id": "rev_doc", "reason": "Needs physician review."}
        }
    )
    reviewer_id: str
    reason: str


class AuditEventOut(BaseModel):
    id: int
    action: str
    actor_user_id: str
    actor_role: str
    occurred_at: datetime
    details: dict[str, Any]


# Payload and errors included: support needs them to explain a rejected submission.
class SubmissionAttemptOut(BaseModel):
    id: int
    http_request_id: str
    practice_id: str
    user_id: str
    received_at: datetime
    outcome: str
    errors: list[Any]
    payload: dict[str, Any]
    prior_auth_request_id: uuid.UUID | None


class ReviewerWorkloadOut(BaseModel):
    reviewer_id: str
    name: str
    open_requests: int


class RequestSearch(PageQuery):
    """Every filter is optional; each one given narrows the results."""

    status: RequestStatus | None = None
    practice_id: str | None = None
    reviewer_id: str | None = None  # the assigned reviewer
    member_id: str | None = None


class SubmissionAttemptSearch(PageQuery):
    """Every filter is optional; both time bounds are inclusive."""

    http_request_id: str | None = None  # the request_id an office quotes to support
    practice_id: str | None = None
    user_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None
