"""HTTP routes for provider office users. Business rules live in app/services."""

import uuid

from fastapi import APIRouter, Body, Depends, Header, Response

from app.api.paging import PageDep
from app.auth import office_only
from app.db.models import Notification, PriorAuthRequest, RequestStatus
from app.schemas.common import error_responses
from app.schemas.office import NotificationOut, OfficeRequestOut
from app.services.notifications import NotificationServiceDep
from app.services.request_reads import RequestReadServiceDep
from app.services.submission import SubmissionServiceDep

router = APIRouter(prefix="/v1/office", tags=["office"], dependencies=[Depends(office_only)])


@router.post(
    "/requests",
    status_code=201,
    response_model=OfficeRequestOut,
    summary="Submit a prior-authorization request",
    description="201 with the new request. Send an `Idempotency-Key` header so a retry cannot create a duplicate: the same key and body returns the original request with 200.",
    responses=error_responses(401, 403, 409, 422),
)
def submit_request(
    service: SubmissionServiceDep,
    response: Response,
    body: dict = Body(...),  # raw dict: the service validates it, so rejections are recorded
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PriorAuthRequest:
    prior_auth_request, created = service.submit_request(body, idempotency_key)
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
    service: RequestReadServiceDep, page: PageDep, status: RequestStatus | None = None
) -> list[PriorAuthRequest]:
    return service.list_requests(status=status, limit=page.limit, offset=page.offset)


@router.get(
    "/requests/{request_id}",
    response_model=OfficeRequestOut,
    summary="Get one request",
    description="Returns 404 for a request that does not exist or belongs to another practice.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(service: RequestReadServiceDep, request_id: uuid.UUID) -> PriorAuthRequest:
    return service.get_request(request_id)


@router.get(
    "/notifications",
    response_model=list[NotificationOut],
    summary="List decision notifications",
    description="Oldest first. Poll with `unacknowledged=true` and acknowledge each one after you have processed it.",
    responses=error_responses(401, 403, 422),
)
def list_notifications(
    service: NotificationServiceDep, page: PageDep, unacknowledged: bool = False
) -> list[Notification]:
    return service.list_notifications(
        unacknowledged=unacknowledged, limit=page.limit, offset=page.offset
    )


@router.post(
    "/notifications/{notification_id}/acknowledge",
    response_model=NotificationOut,
    summary="Acknowledge a notification",
    description="Idempotent: acknowledging twice keeps the first acknowledgement time.",
    responses=error_responses(401, 403, 404, 422),
)
def acknowledge_notification(service: NotificationServiceDep, notification_id: int) -> Notification:
    return service.acknowledge_notification(notification_id)
