"""HTTP routes for members (patients). Business rules live in app/services."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.paging import PageDep
from app.auth import member_only
from app.db.models import Outcome, PriorAuthRequest
from app.schemas.common import error_responses
from app.schemas.member import MemberProcedureOut, MemberRequestOut
from app.services.request_reads import RequestReadService

router = APIRouter(prefix="/v1/member", tags=["member"], dependencies=[Depends(member_only)])


def to_member_out(req: PriorAuthRequest) -> MemberRequestOut:
    """Built field by field from a whitelist, never by dumping the ORM row: members must not
    see notes, rationale, reviewer ids, diagnosis or internal denial codes."""
    return MemberRequestOut(
        id=req.id,
        status=req.status,
        date_of_service=req.date_of_service,
        submitted_at=req.submitted_at,
        decided_at=req.decided_at,
        practice_name=req.practice.name,
        procedures=[
            MemberProcedureOut(
                code=p.code,
                units=p.units,
                outcome=p.outcome,
                denial_reason=p.denial_reason.member_label if p.outcome == Outcome.denied else None,
            )
            for p in req.procedures
        ],
    )


@router.get(
    "/requests",
    response_model=list[MemberRequestOut],
    summary="List your requests",
    description="Your own requests, newest first, without clinical details.",
    responses=error_responses(401, 403, 422),
)
def list_requests(
    page: PageDep,
    service: Annotated[RequestReadService, Depends()],
) -> list[MemberRequestOut]:
    rows = service.list_requests(limit=page.limit, offset=page.offset)
    return [to_member_out(r) for r in rows]


@router.get(
    "/requests/{request_id}",
    response_model=MemberRequestOut,
    summary="Get one of your requests",
    description="Returns 404 for a request that is not yours.",
    responses=error_responses(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    service: Annotated[RequestReadService, Depends()],
) -> MemberRequestOut:
    return to_member_out(service.get_request(request_id))
