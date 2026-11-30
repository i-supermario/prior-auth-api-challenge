"""HTTP routes for clinical reviewers. Business rules live in app/services."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.routing import Page, get_page, get_request_context
from app.auth import CurrentUser, reviewer_only
from app.clock import get_now
from app.db.models import PriorAuthRequest
from app.db.session import get_db
from app.schemas.common import error_responses
from app.schemas.reviewer import DecisionIn, ReviewerRequestOut
from app.services.context import RequestContext
from app.services.request_reads import RequestReadService
from app.services.review import ReviewService

router = APIRouter(prefix="/v1/reviewer", tags=["reviewer"])


def get_review_service(
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
    now: datetime = Depends(get_now),
    context: RequestContext = Depends(get_request_context),
) -> ReviewService:
    return ReviewService(db, current_user, now, context)


def get_request_reads(
    current_user: CurrentUser = Depends(reviewer_only),
    db: Session = Depends(get_db),
    context: RequestContext = Depends(get_request_context),
) -> RequestReadService:
    return RequestReadService(db, current_user, context)


@router.get(
    "/queue",
    response_model=list[ReviewerRequestOut],
    summary="List unclaimed requests",
    description="Submitted requests waiting for a reviewer, excluding patients the reviewer treats.",
    responses=error_responses(401, 403, 422),
)
def queue(
    page: Page = Depends(get_page),
    service: ReviewService = Depends(get_review_service),
) -> list[PriorAuthRequest]:
    return service.list_queue(limit=page.limit, offset=page.offset)


@router.post(
    "/requests/{request_id}/claim",
    response_model=ReviewerRequestOut,
    summary="Claim a request",
    description="Moves the request to `in_review` and assigns it to the caller. Only one reviewer can win.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def claim_request(
    request_id: uuid.UUID,
    service: ReviewService = Depends(get_review_service),
) -> PriorAuthRequest:
    return service.claim(request_id)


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
    service: ReviewService = Depends(get_review_service),
) -> PriorAuthRequest:
    return service.decide(request_id, body)


@router.get(
    "/requests",
    response_model=list[ReviewerRequestOut],
    summary="List your requests",
    description="Requests assigned to, or decided by, the caller. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    page: Page = Depends(get_page),
    service: RequestReadService = Depends(get_request_reads),
) -> list[PriorAuthRequest]:
    return service.list_requests(limit=page.limit, offset=page.offset)


@router.get(
    "/requests/{request_id}",
    response_model=ReviewerRequestOut,
    summary="Get one request",
    description="Returns 404 for a request the caller has not been assigned.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    service: RequestReadService = Depends(get_request_reads),
) -> PriorAuthRequest:
    return service.get_request(request_id)
