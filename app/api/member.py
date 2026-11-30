"""HTTP routes for members (patients). Business rules live in app/services."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.auth import member_only
from app.db.models import PriorAuthRequest
from app.schemas.common import PageQuery, error_responses
from app.schemas.member import MemberRequestOut
from app.services.request_reads import RequestReadServiceDep

router = APIRouter(prefix="/v1/member", tags=["member"], dependencies=[Depends(member_only)])


@router.get(
    "/requests",
    response_model=list[MemberRequestOut],
    summary="List your requests",
    description="Your own requests, newest first, without clinical details.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    service: RequestReadServiceDep, query: Annotated[PageQuery, Query()]
) -> list[PriorAuthRequest]:
    return service.list_requests(**query.model_dump())


@router.get(
    "/requests/{request_id}",
    response_model=MemberRequestOut,
    summary="Get one of your requests",
    description="Returns 404 for a request that is not yours.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(service: RequestReadServiceDep, request_id: uuid.UUID) -> PriorAuthRequest:
    return service.get_request(request_id)
