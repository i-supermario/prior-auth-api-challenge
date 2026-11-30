import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.routing import route_template
from app.api.schemas.common import error_responses
from app.api.schemas.office import NotificationOut, OfficeRequestOut, SubmissionIn
from app.auth import CurrentUser, Role, require_role
from app.clock import get_now
from app.db.models import PriorAuthRequest
from app.db.session import get_db
from app.domain import notifications, submission
from app.domain.audit import log_phi_access
from app.domain.visibility import get_visible_request, visible_requests_query
from app.errors import DomainError, ValidationFailed, field_errors_from_pydantic

router = APIRouter(prefix="/v1/office", tags=["office"])
office_only = require_role(Role.office)


@router.post(
    "/requests",
    status_code=201,
    response_model=OfficeRequestOut,
    summary="Submit a prior-authorization request",
    description="Validates in two phases, each returning all its errors together: (1) body shape and types (`INVALID_FIELD`, including missing required fields); (2) once the body parses, every business rule. Send an `Idempotency-Key` header so a retry cannot create a duplicate: the same key and body returns the original request with 200.",
    responses=error_responses(401, 403, 409, 422),
)
def submit_request(
    request: Request,
    response: Response,
    body: dict = Body(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> OfficeRequestOut:
    http_request_id = request.state.request_id
    try:
        payload = parse_submission(body)
        prior_auth_request, created = submission.submit(
            db, current_user, payload, idempotency_key, http_request_id, now
        )
    except DomainError as exc:
        db.rollback()  # nothing from a rejected submission is kept, so its key stays free
        submission.record_attempt(db, current_user, http_request_id, body, exc.errors, now)
        db.commit()
        raise

    # Same transaction as the request: both are committed, or neither.
    submission.record_attempt(
        db, current_user, http_request_id, body, [], now, prior_auth_request.id
    )
    db.commit()

    if not created:
        response.status_code = 200  # idempotent replay
    return OfficeRequestOut.model_validate(prior_auth_request, from_attributes=True)


@router.get(
    "/requests",
    response_model=list[OfficeRequestOut],
    summary="List requests for your practice",
    description="Newest first. Filter by `status`; page with `limit` and `offset`.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    request: Request,
    status: Literal["submitted", "in_review", "approved", "denied", "partially_approved"]
    | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
) -> list[OfficeRequestOut]:
    query = visible_requests_query(current_user)
    if status:
        query = query.where(PriorAuthRequest.status == status)
    rows = db.scalars(
        query.order_by(PriorAuthRequest.submitted_at.desc(), PriorAuthRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    log_phi_access(
        db, current_user, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    out = [OfficeRequestOut.model_validate(r, from_attributes=True) for r in rows]
    db.commit()  # after serializing: commit expires the loaded rows
    return out


@router.get(
    "/requests/{request_id}",
    response_model=OfficeRequestOut,
    summary="Get one request",
    description="Returns 404 for a request that does not exist or belongs to another practice.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
) -> OfficeRequestOut:
    found = get_visible_request(db, current_user, request_id)
    log_phi_access(db, current_user, route_template(request), request.state.request_id, [found.id])
    out = OfficeRequestOut.model_validate(found, from_attributes=True)
    db.commit()  # after serializing: commit expires the loaded rows
    return out


def _notification_out(notification, request_status: str) -> NotificationOut:
    return NotificationOut(
        id=notification.id,
        kind=notification.kind,
        request_id=notification.request_id,
        request_status=request_status,
        created_at=notification.created_at,
        acknowledged_at=notification.acknowledged_at,
    )


@router.get(
    "/notifications",
    response_model=list[NotificationOut],
    summary="List decision notifications",
    description="Oldest first. Poll with `unacknowledged=true` and acknowledge each one after you have processed it.",
    responses=error_responses(401, 403, 422),
)
def list_notifications(
    request: Request,
    unacknowledged: bool = False,
    limit: int = Query(50, ge=1, le=100),
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
) -> list[NotificationOut]:
    rows = notifications.list_notifications(db, current_user.practice_id, unacknowledged, limit)
    # Request ids and statuses are PHI, so reading them is logged.
    log_phi_access(
        db,
        current_user,
        route_template(request),
        request.state.request_id,
        [n.request_id for n, _ in rows],
    )
    out = [_notification_out(n, status) for n, status in rows]
    db.commit()  # after serializing: commit expires the loaded rows
    return out


@router.post(
    "/notifications/{notification_id}/ack",
    response_model=NotificationOut,
    summary="Acknowledge a notification",
    description="Idempotent: acknowledging twice keeps the first acknowledgement time.",
    responses=error_responses(401, 403, 404, 422),
)
def acknowledge_notification(
    notification_id: int,
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> NotificationOut:
    notification, status = notifications.acknowledge(db, current_user, notification_id, now)
    out = _notification_out(notification, status)
    db.commit()
    return out


def parse_submission(body: dict) -> SubmissionIn:
    try:
        return SubmissionIn.model_validate(body)
    except ValidationError as exc:
        errors = field_errors_from_pydantic(exc.errors())
        raise ValidationFailed("VALIDATION_FAILED", "Request validation failed", errors) from None
