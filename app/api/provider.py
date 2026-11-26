import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.deps import route_template
from app.api.schemas.common import problems
from app.api.schemas.provider import NotificationOut, RequestOut, SubmissionIn
from app.auth import Principal, Role, require_role
from app.clock import get_now
from app.db.models import AuthRequest
from app.db.session import get_attempt_session, get_db
from app.domain import notifications, submission
from app.domain.audit import log_phi_access
from app.domain.visibility import get_visible, visible_requests
from app.errors import DomainError, ValidationFailed, field_errors_from_pydantic

router = APIRouter(prefix="/v1/provider", tags=["provider"])
office_only = require_role(Role.provider_office)


@router.post(
    "/requests",
    status_code=201,
    response_model=RequestOut,
    summary="Submit a prior-authorization request",
    description="Validates in two phases, each returning all its errors together: (1) body shape and types (`INVALID_FIELD`, including missing required fields); (2) once the body parses, every business rule. Send an `Idempotency-Key` header so a retry cannot create a duplicate: the same key and body returns the original request with 200.",
    responses=problems(401, 403, 409, 422),
)
def submit_request(
    request: Request,
    response: Response,
    # Raw dict so shape errors (e.g. units="abc") are validated here and logged as attempts.
    # shortcut: a body that isn't a JSON object never reaches this handler; it gets the
    # global 422 and no attempt row.
    body: dict = Body(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
    attempt_db: Session = Depends(get_attempt_session),
    now: datetime = Depends(get_now),
) -> RequestOut:
    http_request_id = request.state.request_id
    try:
        payload = _parse(body)
        auth_request, created = submission.submit(
            db, principal, payload, idempotency_key, http_request_id, now
        )
    except DomainError as exc:
        db.rollback()  # nothing from a rejected submission is kept, so its key stays free
        submission.record_attempt(attempt_db, principal, http_request_id, body, exc.errors, now)
        attempt_db.commit()
        raise

    db.commit()
    # After the main commit, so the attempt can point at a request that really exists.
    submission.record_attempt(
        attempt_db, principal, http_request_id, body, [], now, auth_request.id
    )
    attempt_db.commit()

    if not created:
        response.status_code = 200  # idempotent replay
    return RequestOut.model_validate(auth_request, from_attributes=True)


@router.get(
    "/requests",
    response_model=list[RequestOut],
    summary="List requests for your practice",
    description="Newest first. Filter by `status`; page with `limit` and `offset`.",
    responses=problems(401, 403, 422),
)
def list_requests(
    request: Request,
    status: Literal["submitted", "in_review", "approved", "denied", "partially_approved"]
    | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
) -> list[RequestOut]:
    query = visible_requests(principal)
    if status:
        query = query.where(AuthRequest.status == status)
    rows = db.scalars(
        query.order_by(AuthRequest.submitted_at.desc(), AuthRequest.id).limit(limit).offset(offset)
    ).all()
    log_phi_access(
        db, principal, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    out = [RequestOut.model_validate(r, from_attributes=True) for r in rows]
    db.commit()  # after serializing: commit expires the loaded rows
    return out


@router.get(
    "/requests/{request_id}",
    response_model=RequestOut,
    summary="Get one request",
    description="Returns 404 for a request that does not exist or belongs to another practice.",
    responses=problems(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
) -> RequestOut:
    found = get_visible(db, principal, request_id)
    log_phi_access(db, principal, route_template(request), request.state.request_id, [found.id])
    out = RequestOut.model_validate(found, from_attributes=True)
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
    responses=problems(401, 403, 422),
)
def list_notifications(
    request: Request,
    unacknowledged: bool = False,
    limit: int = Query(50, ge=1, le=100),
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
) -> list[NotificationOut]:
    rows = notifications.list_notifications(db, principal.practice_id, unacknowledged, limit)
    # Request ids and statuses are PHI, so reading them is logged.
    log_phi_access(
        db,
        principal,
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
    responses=problems(401, 403, 404, 422),
)
def acknowledge_notification(
    notification_id: int,
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
) -> NotificationOut:
    notification, status = notifications.acknowledge(db, principal, notification_id, now)
    out = _notification_out(notification, status)
    db.commit()
    return out


def _parse(body: dict) -> SubmissionIn:
    try:
        return SubmissionIn.model_validate(body)
    except ValidationError as exc:
        raise ValidationFailed(
            "VALIDATION_FAILED",
            "Request validation failed",
            field_errors_from_pydantic(exc.errors()),
        ) from None
