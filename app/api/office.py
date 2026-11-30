"""HTTP routes for provider office users. Business rules live in app/services."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Response

from app.api.paging import PageDep
from app.auth import office_only
from app.db.models import Notification, PriorAuthRequest, RequestStatus
from app.schemas.common import error_responses
from app.schemas.office import NotificationOut, OfficeRequestOut
from app.services.notifications import NotificationService
from app.services.request_reads import RequestReadService
from app.services.submission import SubmissionService

router = APIRouter(prefix="/v1/office", tags=["office"], dependencies=[Depends(office_only)])


@router.post(
    "/requests",
    status_code=201,
    response_model=OfficeRequestOut,
    summary="Submit a prior-authorization request",
    responses=error_responses(401, 403, 409, 422),
)
def submit_request(
    service: Annotated[SubmissionService, Depends()],
    response: Response,
    body: dict = Body(...),  # raw dict: the service validates it, so rejections are recorded
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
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
    page: PageDep,
    service: Annotated[RequestReadService, Depends()],
    status: RequestStatus | None = None,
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
    service: Annotated[RequestReadService, Depends()],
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
    page: PageDep,
    service: Annotated[NotificationService, Depends()],
    unacknowledged: bool = False,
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
    service: Annotated[NotificationService, Depends()],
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
