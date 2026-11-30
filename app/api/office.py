"""HTTP routes for provider office users. Business rules live in app/services."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Body, Depends, Header, Response
from sqlalchemy.orm import Session

from app.api.routing import Page, get_page, get_request_context
from app.auth import CurrentUser, office_only
from app.clock import get_now
from app.db.models import Notification, PriorAuthRequest, RequestStatus
from app.db.session import get_db
from app.schemas.common import error_responses
from app.schemas.office import NotificationOut, OfficeRequestOut
from app.services.context import RequestContext
from app.services.notifications import NotificationService
from app.services.request_reads import RequestReadService
from app.services.submission import SubmissionService

router = APIRouter(prefix="/v1/office", tags=["office"])


def get_submission_service(
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
    context: RequestContext = Depends(get_request_context),
) -> SubmissionService:
    return SubmissionService(db, current_user, now, context)


def get_request_reads(
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
    context: RequestContext = Depends(get_request_context),
) -> RequestReadService:
    return RequestReadService(db, current_user, context)


def get_notification_service(
    current_user: CurrentUser = Depends(office_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
    context: RequestContext = Depends(get_request_context),
) -> NotificationService:
    return NotificationService(db, current_user, now, context)


@router.post(
    "/requests",
    status_code=201,
    response_model=OfficeRequestOut,
    summary="Submit a prior-authorization request",
    responses=error_responses(401, 403, 409, 422),
)
def submit_request(
    response: Response,
    body: dict = Body(...),  # raw dict: the service validates it, so rejections are recorded
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    service: SubmissionService = Depends(get_submission_service),
) -> PriorAuthRequest:
    prior_auth_request, created = service.submit(body, idempotency_key)
    if not created:
        response.status_code = 200  # idempotent replay
    return prior_auth_request


@router.get(
    "/requests",
    response_model=list[OfficeRequestOut],
    summary="List requests for your practice",
    description="Newest first. Filter by `status`; page with `limit` and `offset`.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    status: RequestStatus | None = None,
    page: Page = Depends(get_page),
    service: RequestReadService = Depends(get_request_reads),
) -> list[PriorAuthRequest]:
    return service.list_requests(status=status, limit=page.limit, offset=page.offset)


@router.get(
    "/requests/{request_id}",
    response_model=OfficeRequestOut,
    summary="Get one request",
    description="Returns 404 for a request that does not exist or belongs to another practice.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    service: RequestReadService = Depends(get_request_reads),
) -> PriorAuthRequest:
    return service.get_request(request_id)


@router.get(
    "/notifications",
    response_model=list[NotificationOut],
    summary="List decision notifications",
    description="Oldest first. Poll with `unacknowledged=true` and acknowledge each one after you have processed it.",
    responses=error_responses(401, 403, 422),
)
def list_notifications(
    unacknowledged: bool = False,
    page: Page = Depends(get_page),
    service: NotificationService = Depends(get_notification_service),
) -> list[NotificationOut]:
    rows = service.list_notifications(
        unacknowledged=unacknowledged, limit=page.limit, offset=page.offset
    )
    return [to_notification_out(n, status) for n, status in rows]


@router.post(
    "/notifications/{notification_id}/ack",
    response_model=NotificationOut,
    summary="Acknowledge a notification",
    description="Idempotent: acknowledging twice keeps the first acknowledgement time.",
    responses=error_responses(401, 403, 404, 422),
)
def acknowledge_notification(
    notification_id: int,
    service: NotificationService = Depends(get_notification_service),
) -> NotificationOut:
    notification, status = service.acknowledge(notification_id)
    return to_notification_out(notification, status)


def to_notification_out(notification: Notification, request_status: str) -> NotificationOut:
    return NotificationOut(
        id=notification.id,
        kind=notification.kind,
        request_id=notification.request_id,
        request_status=request_status,
        created_at=notification.created_at,
        acknowledged_at=notification.acknowledged_at,
    )
