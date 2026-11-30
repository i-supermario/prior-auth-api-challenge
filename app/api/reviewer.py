"""HTTP routes for clinical reviewers. Business rules live in app/services."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.auth import reviewer_only
from app.db.models import PriorAuthRequest
from app.schemas.common import PageQuery, error_responses
from app.schemas.reviewer import DecisionIn, ReviewerRequestOut
from app.services.request_reads import RequestReadServiceDep
from app.services.review import ReviewServiceDep

router = APIRouter(prefix="/v1/reviewer", tags=["reviewer"], dependencies=[Depends(reviewer_only)])


@router.get(
    "/queue",
    response_model=list[ReviewerRequestOut],
    summary="List unclaimed requests",
    description="Submitted requests waiting for a reviewer, oldest first, excluding patients the reviewer treats.",
    responses=error_responses(401, 403, 422),
)
def list_queue(
    service: ReviewServiceDep, query: Annotated[PageQuery, Query()]
) -> list[PriorAuthRequest]:
    return service.list_queue(**query.model_dump())


@router.post(
    "/requests/{request_id}/claim",
    response_model=ReviewerRequestOut,
    summary="Claim a request",
    description="Moves the request to `in_review` and assigns it to the caller. Only one reviewer can win.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def claim_request(service: ReviewServiceDep, request_id: uuid.UUID) -> PriorAuthRequest:
    return service.claim_request(request_id)


@router.post(
    "/requests/{request_id}/decision",
    response_model=ReviewerRequestOut,
    summary="Decide a request",
    description="One decision per procedure. The request becomes `approved`, `denied` or `partially_approved` and is final.",
    responses=error_responses(401, 403, 404, 409, 422),
)
def decide_request(
    service: ReviewServiceDep, request_id: uuid.UUID, body: DecisionIn
) -> PriorAuthRequest:
    return service.decide_request(request_id, body)


@router.get(
    "/requests",
    response_model=list[ReviewerRequestOut],
    summary="List your requests",
    description="Requests assigned to, or decided by, the caller. Newest first.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    service: RequestReadServiceDep, query: Annotated[PageQuery, Query()]
) -> list[PriorAuthRequest]:
    return service.list_requests(**query.model_dump())


@router.get(
    "/requests/{request_id}",
    response_model=ReviewerRequestOut,
    summary="Get one request",
    description="Returns 404 for a request the caller has not been assigned.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(service: RequestReadServiceDep, request_id: uuid.UUID) -> PriorAuthRequest:
    return service.get_request(request_id)
